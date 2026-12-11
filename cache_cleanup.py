from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from dedupe_liveries import dedupe_location, load_candidates, write_report
from import_liveries import SIGNATURE_FIELDS, entry_id, signature
from livery_cache_lock import CacheBusy, cache_guard, path_digest
from livery_paths import DEFAULT_BACKUP_ROOT, ImportBlocked, app_data_root, check_path, is_link, validate_paths
from livery_settings import Settings
from restore_liveries import token_for
from unpack_liveries import BATCH_PREFIX


ACCOUNT_KEY = re.compile(r"[0-9a-f]{64}")

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    FILE_READ_ATTRIBUTES = 0x80
    FILE_SHARE_READ_WRITE = 0x03
    OPEN_EXISTING = 3
    DIRECTORY_NO_REPARSE = 0x02200000  # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT


@contextmanager
def pin_directory(path: Path):
    if os.name != "nt":
        yield check_path(path, directory=True)
        return
    # Omitting FILE_SHARE_DELETE prevents Windows from renaming a parent while we traverse it.
    handle = create_file(str(path), FILE_READ_ATTRIBUTES, FILE_SHARE_READ_WRITE, None,
                         OPEN_EXISTING, DIRECTORY_NO_REPARSE, None)
    if handle == INVALID_HANDLE:
        code = ctypes.get_last_error()
        raise OSError(0, ctypes.FormatError(code).strip(), str(path), code)
    try:
        yield check_path(path, directory=True)
    finally:
        close_handle(handle)


def read_manifest(path: Path) -> tuple[dict, str]:
    info = check_path(path)
    data = path.read_bytes()
    if signature(check_path(path)) != signature(info):
        raise ImportBlocked(f"读取期间记录发生变化。{path}")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ImportBlocked(f"记录格式无效。{path}")
    return result, hashlib.sha256(data).hexdigest()


def walk_tree(path: Path) -> dict:
    found = {}

    def check_signature(item: Path, before: tuple, after: tuple, phase: str) -> None:
        if before != after:
            changes = "\n".join(
                f"{field}  {old} → {new}"
                for field, old, new in zip(SIGNATURE_FIELDS, before, after, strict=True)
                if old != new
            )
            raise ImportBlocked(f"读取期间目录发生变化。\n{item}\n{phase}与首次读取相比：\n{changes}")

    def visit(item: Path) -> None:
        info = item.lstat()
        if is_link(info):
            kind = "link"
        elif stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISREG(info.st_mode):
            kind = "file"
        else:
            raise ImportBlocked(f"目录包含无法识别的文件类型。{item}")
        before = signature(info)
        found[item.relative_to(path).as_posix()] = (kind, before)
        if kind == "directory":
            with pin_directory(item) as pinned:
                check_signature(item, before, signature(pinned), "打开目录后")
                for child in sorted(item.iterdir()):
                    visit(child)
        check_signature(item, before, signature(item.lstat()), "遍历完成后" if kind == "directory" else "结束检查时")

    visit(path)
    return found


def tree_size(tree: dict) -> int:
    return sum(info[2] for kind, info in tree.values() if kind == "file")


@dataclass(frozen=True)
class CacheObject:
    kind: str
    root: Path
    path: Path
    layout: str
    account_key: str | None = None
    discovery_error: str | None = None

    @property
    def id(self) -> str:
        return path_digest(self.path)


class CacheCleanup:
    def __init__(self, settings: Settings, saves: tuple[Path, ...] = ()):
        self.settings = settings
        self.state = app_data_root().resolve()
        self.receipts = self.state / "cache-deletions"
        self.roots = {"backup": settings.backup_root.resolve(), "staging": settings.staging_root.resolve()}
        validate_paths(download=settings.download_root, staging=self.roots["staging"],
                       backup=self.roots["backup"], state=self.state)
        for save in dict.fromkeys((*saves, settings.save_path)):
            validate_paths(staging=self.roots["staging"], backup=self.roots["backup"], save=save)

    def objects(self, kind: str) -> tuple[list[CacheObject], str | None]:
        root = self.roots[kind]
        items = []
        if not root.exists(follow_symlinks=False):
            return items, None
        try:
            with pin_directory(root):
                for path in sorted(root.iterdir()):
                    try:
                        info = path.lstat()
                    except OSError as error:
                        items.append(CacheObject(kind, root, path, "unknown", discovery_error=str(error)))
                        continue
                    if kind == "backup" and path.name == "snapshots":
                        self.add_snapshots(root, path, items)
                    elif stat.S_ISDIR(info.st_mode) or is_link(info):
                        if kind == "staging":
                            layout = "batch" if path.name.startswith(BATCH_PREFIX) else "unknown"
                            items.append(CacheObject(kind, root, path, layout))
                        else:
                            key = path.name if ACCOUNT_KEY.fullmatch(path.name) else None
                            items.append(CacheObject(kind, root, path, "legacy" if key else "unknown", key))
        except (OSError, ValueError) as error:
            return items, str(error)
        return items, None

    @staticmethod
    def add_snapshots(root: Path, path: Path, items: list[CacheObject]) -> None:
        try:
            with pin_directory(path):
                keys = sorted(path.iterdir())
        except (OSError, ValueError) as error:
            items.append(CacheObject("backup", root, path, "unknown", discovery_error=str(error)))
            return
        for folder in keys:
            try:
                if not ACCOUNT_KEY.fullmatch(folder.name):
                    raise ImportBlocked("无效的账号摘要。")
                with pin_directory(path), pin_directory(folder):
                    children = sorted(folder.iterdir())
            except (OSError, ValueError) as error:
                items.append(CacheObject("backup", root, folder, "unknown", discovery_error=str(error)))
                continue
            for child in children:
                try:
                    info = child.lstat()
                except OSError as error:
                    items.append(CacheObject("backup", root, child, "snapshot", folder.name, str(error)))
                    continue
                if stat.S_ISDIR(info.st_mode) or is_link(info):
                    items.append(CacheObject("backup", root, child, "snapshot", folder.name))

    def boundary(self, item: CacheObject) -> tuple[list[int], list[int]]:
        if self.roots[item.kind] != item.root or item.layout == "unknown":
            raise ImportBlocked("目录归属无法核实。")
        relative = item.path.relative_to(item.root)
        expected = 3 if item.layout == "snapshot" else 1
        if (len(relative.parts) != expected or (expected == 3 and relative.parts[:2] != ("snapshots", item.account_key))
                or (item.layout == "legacy" and relative.name != item.account_key)):
            raise ImportBlocked("缓存对象超出允许的删除范围。")
        root_id = entry_id(check_path(item.root, directory=True))
        for parent in reversed(tuple(path for path in item.path.parents if path.is_relative_to(item.root) and path != item.root)):
            check_path(parent, directory=True)
        item_id = entry_id(check_path(item.path, directory=True))
        if not root_id[1] or not item_id[1] or item.path.resolve(strict=True) != item.path:
            raise ImportBlocked("缓存对象的目录身份无法核实。")
        return root_id, item_id

    @contextmanager
    def pin_container(self, item: CacheObject):
        with ExitStack() as stack:
            for parent in reversed(tuple(path for path in item.path.parents if path.is_relative_to(item.root))):
                stack.enter_context(pin_directory(parent))
            yield

    def receipt_path(self, item: CacheObject) -> Path:
        return self.receipts / (item.id + ".json")

    def partial(self, item: CacheObject, identity: tuple[list[int], list[int]]) -> dict | None:
        receipt = self.receipt_path(item)
        if not receipt.exists(follow_symlinks=False):
            return None
        check_path(self.receipts, directory=True)
        record, _ = read_manifest(receipt)
        if (record.get("identity"), record.get("path"), record.get("kind")) != (
            list(identity), str(item.path), item.kind,
        ):
            return None
        return record

    def metadata(self, item: CacheObject, tree: dict) -> tuple[dict, str]:
        manifest, digest = read_manifest(item.path / "manifest.json")
        if manifest.get("schema_version") != 1:
            raise ImportBlocked("缺少受支持的缓存清单版本。")
        associated = {"created_at": manifest.get("created_at"), "name": item.path.name, "account": None}
        if item.layout == "batch":
            load_candidates(manifest, item.path)
            if tree.get("candidates", ("",))[0] != "directory":
                raise ImportBlocked("暂存批次缺少候选目录。")
            source = Path(manifest["source_root"])
            if not source.is_absolute():
                raise ImportBlocked("暂存清单缺少有效的下载目录。")
            validate_paths(download=source, staging=item.path)
            binding = manifest.get("backed_up_save")
            if (item.path / "dedupe.json").exists(follow_symlinks=False):
                binding, _ = read_manifest(item.path / "dedupe.json")
            if binding is not None:
                location, _ = dedupe_location(binding)
                validate_paths(staging=item.path, save=location.account)
                associated["account"] = str(location.account)
            return associated, digest

        account = Path(manifest["account_root"])
        if not account.is_absolute() or ".." in account.parts or path_digest(account) != item.account_key:
            raise ImportBlocked("全量备份清单与账号摘要不匹配。")
        validate_paths(backup=item.path, save=account)
        legacy = item.layout == "legacy"
        if not legacy and manifest.get("batch_id") != item.path.name:
            raise ImportBlocked("全量备份清单与批次或操作编号不匹配。")
        if legacy and any(name != "." and "/" not in name and name not in {"files", "manifest.json"} for name in tree):
            raise ImportBlocked("旧版账号全量备份目录还包含归属未确认的内容。")
        entries = manifest.get("entries")
        if (not isinstance(entries, dict) or not isinstance(entries.get("."), dict)
                or entries["."].get("type") != "directory"):
            raise ImportBlocked("全量备份清单缺少完整目录结构。")
        expected = {}
        for name, info in entries.items():
            if not isinstance(info, dict) or info.get("type") not in {"file", "directory", "link"}:
                raise ImportBlocked("全量备份清单包含无法识别的项目。")
            relative = Path(name)
            if relative.is_absolute() or relative.drive or ".." in relative.parts or relative.as_posix() != name:
                raise ImportBlocked("全量备份清单包含无效路径。")
            if info["type"] == "link":
                continue
            key = "files" if name == "." else "files/" + name
            expected[key] = info["type"]
            actual = tree.get(key)
            if not actual or actual[0] != info["type"]:
                raise ImportBlocked(f"备份缺少清单中的项目。{name}")
            if info["type"] == "file" and (actual[1][2] != info.get("size")
                    or not isinstance(info.get("sha256"), str) or not ACCOUNT_KEY.fullmatch(info["sha256"])):
                raise ImportBlocked(f"备份文件大小或清单摘要无效。{name}")
        if {name for name, (kind, _) in tree.items()
            if (name == "files" or name.startswith("files/")) and kind != "link"} != set(expected):
            raise ImportBlocked("全量备份包含与清单不匹配的文件或目录。")
        if any(name not in {".", "manifest.json", "files"} and not name.startswith("files/") and kind != "link"
               for name, (kind, _) in tree.items()):
            raise ImportBlocked("快照根目录包含归属不明的内容。")
        associated.update(account=str(account), name="旧版账号全量备份" if legacy else item.path.name,
                          author=manifest.get("operation_kind") == "author")
        return associated, digest

    def check_pending(self, item: CacheObject, data: dict) -> None:
        account = data.get("account")
        key = item.account_key or (path_digest(Path(account)) if account else None)
        if not key:
            return
        state = self.state / "accounts" / key
        if state.exists(follow_symlinks=False):
            check_path(state, directory=True)
        backup_roots = dict.fromkeys((self.roots["backup"], DEFAULT_BACKUP_ROOT.resolve()))
        records = [state / "author-pending.json", state / "restore-pending.json",
                   *(root / f"{key}.restore-pending.json" for root in backup_roots)]
        if item.kind == "staging":
            for filename in ("import.json", "manifest.json"):
                path = item.path / filename
                if path.exists(follow_symlinks=False):
                    report, _ = read_manifest(path)
                    if report.get("backup_root"):
                        backup_root = Path(report["backup_root"])
                        if backup_root.is_absolute():
                            records.append(backup_root / f"{key}.restore-pending.json")
        for path in dict.fromkeys(records):
            if not path.exists(follow_symlinks=False):
                continue
            record, _ = read_manifest(path)
            backup = record.get("backup_manifest")
            uses_snapshot = item.kind == "backup" and backup and Path(backup) == item.path / "manifest.json"
            uses_batch = item.kind == "staging" and (
                record.get("batch_path") == str(item.path)
                or (not record.get("batch_path") and record.get("batch_id") == item.path.name)
                or (not record.get("batch_path") and backup and Path(backup).parent.name == item.path.name)
                or (not record.get("batch_path") and not record.get("batch_id") and record.get("action") == "full"
                    and backup and Path(backup).parent.name == key)
            )
            if uses_snapshot or uses_batch:
                raise CacheBusy("此对象关联的存档操作尚未完成。")

    def describe(self, item: CacheObject) -> tuple[dict, dict]:
        info = {"id": item.id, "kind": item.kind, "layout": item.layout, "path": str(item.path),
                "name": item.path.name, "status": "invalid", "size": None, "created_at": None}
        tree = {}
        if item.discovery_error:
            return {**info, "reason": item.discovery_error}, tree
        try:
            with cache_guard(item.path, existing_only=True), self.pin_container(item):
                identity = self.boundary(item)
                tree = walk_tree(item.path)
                info["size"] = tree_size(tree)
                info["created_at"] = datetime.fromtimestamp(tree["."][1][3] / 1e9, timezone.utc).isoformat()
                record = self.partial(item, identity)
                if record is None:
                    data, digest = self.metadata(item, tree)
                    if data.get("created_at") is None:
                        del data["created_at"]
                    info.update(data)
                else:
                    inventory = record.get("inventory", {})
                    if any(inventory.get(name) != [kind, *info[:2]] for name, (kind, info) in tree.items()):
                        raise ImportBlocked("上次删除后，目录出现新增或被替换的项目。")
                    info.update(record["metadata"])
                    digest = record["digest"]
                self.check_pending(item, info)
                if self.boundary(item) != identity:
                    raise ImportBlocked("读取期间目录身份已变化。")
                info.update(status="partial" if record else "ready",
                            reason=record.get("error") if record else None,
                            token=token_for(identity, digest, tree, record),
                            identity=identity, digest=digest)
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as error:
            info["status"] = "busy" if isinstance(error, CacheBusy) else "invalid"
            info["reason"] = str(error)
        return info, tree

    @staticmethod
    def public(info: dict) -> dict:
        return {key: value for key, value in info.items() if key not in {"identity", "token", "digest"}}

    def list(self) -> dict:
        groups = {}
        for kind, root in self.roots.items():
            items, error = self.objects(kind)
            groups[kind] = {"root": str(root), "error": error,
                            "items": [self.public(self.describe(item)[0]) for item in items]}
        return groups

    def selected(self, kind: str, ids: list[str]) -> list[CacheObject]:
        if kind not in self.roots or not isinstance(ids, list) or not ids or any(
            not isinstance(key, str) or not ACCOUNT_KEY.fullmatch(key) for key in ids
        ) or len(set(ids)) != len(ids):
            raise ImportBlocked("请选择同一分组中的缓存对象。")
        items, error = self.objects(kind)
        if error:
            raise ImportBlocked(error)
        by_id = {item.id: item for item in items}
        if any(key not in by_id for key in ids):
            raise ImportBlocked("缓存对象或根目录已变化，请刷新并重新预览。")
        return [by_id[key] for key in ids]

    def detail(self, kind: str, key: str) -> dict:
        item, = self.selected(kind, [key])
        info, tree = self.describe(item)
        return {**self.public(info), "files": [{"path": name, "kind": entry[0],
                                                "size": entry[1][2] if entry[0] == "file" else None}
                                               for name, entry in tree.items() if name != "."]}

    def plan(self, items: list[CacheObject]) -> tuple[dict, list[dict]]:
        entries = []
        for item in items:
            info, _ = self.describe(item)
            if info["status"] not in {"ready", "partial"}:
                raise ImportBlocked(f"{item.path}\n{info.get('reason', '缓存对象不可删除。')}")
            entries.append(info)
        return {"token": token_for([entry["token"] for entry in entries]),
                "items": [self.public(entry) for entry in entries], "count": len(entries),
                "size": sum(entry["size"] for entry in entries)}, entries

    def preview(self, kind: str, ids: list[str]) -> dict:
        return self.plan(self.selected(kind, ids))[0]

    def delete(self, kind: str, ids: list[str], token: str) -> dict:
        items = self.selected(kind, ids)
        with cache_guard(*(item.path for item in items)):
            plan, entries = self.plan(items)
            if plan["token"] != token:
                raise ImportBlocked("缓存对象在预览后发生变化，请重新预览。")
            results = [self.delete_item(item, entry) for item, entry in zip(items, entries, strict=True)]
        return {"items": results, "deleted": sum(item["status"] == "deleted" for item in results),
                "size": sum(item["removed_bytes"] or 0 for item in results)}

    def delete_item(self, item: CacheObject, entry: dict) -> dict:
        receipt = self.receipt_path(item)
        marked = False
        result = {**self.public(entry), "removed_bytes": 0}
        try:
            refreshed, pending = self.describe(item)
            if refreshed.get("token") != entry["token"]:
                raise ImportBlocked("对象已变化，请重新预览。")
            self.receipts.mkdir(parents=True, exist_ok=True)
            check_path(self.receipts, directory=True)
            record = {
                "kind": item.kind, "path": str(item.path), "identity": entry["identity"], "digest": entry["digest"],
                "metadata": {key: entry[key] for key in ("name", "created_at", "account", "author") if key in entry},
                "inventory": {name: [kind, *info[:2]] for name, (kind, info) in pending.items()},
            }
            write_report(receipt, record, durable=True)
            marked = True
            self.remove_tree(item, entry["identity"], pending)
            result.update(status="deleted", reason=None, removed_bytes=entry["size"])
        except (OSError, ValueError, RecursionError) as error:
            result.update(status="failed", reason=str(error))
            if marked:
                record["error"] = str(error)
                try:
                    write_report(receipt, record, durable=True)
                except OSError:
                    pass  # The original receipt still identifies the remaining directory.
                try:
                    self.boundary(item)
                    result["removed_bytes"] = max(0, entry["size"] - tree_size(walk_tree(item.path)))
                except (OSError, ValueError, RecursionError):
                    result["removed_bytes"] = None
        else:
            try:
                receipt.unlink()
            except OSError:
                pass  # The receipt is bound to the removed directory's identity.
        return result

    def remove_tree(self, item: CacheObject, identity: tuple[list[int], list[int]], tree: dict) -> None:
        children = defaultdict(list)
        for name in tree:
            if name != ".":
                children[PurePosixPath(name).parent.as_posix()].append(name)

        def remove(name: str) -> None:
            kind, expected = tree[name]
            path = item.path / name
            info = path.lstat()
            if signature(info) != expected:
                raise ImportBlocked(f"删除期间项目已变化。{path}")
            if kind == "directory":
                with pin_directory(path) as pinned:
                    if signature(pinned) != expected:
                        raise ImportBlocked(f"删除期间子目录已变化。{path}")
                    for child in reversed(children[name]):
                        remove(child)
                if tuple(entry_id(check_path(path, directory=True))) != expected[:2]:
                    raise ImportBlocked(f"删除期间子目录已变化。{path}")
                path.rmdir()
            elif kind == "link" and path.is_junction():
                path.rmdir()
            else:
                path.unlink()

        with self.pin_container(item):
            if self.boundary(item) != identity:
                raise ImportBlocked("删除期间缓存目录身份已变化。")
            remove(".")
