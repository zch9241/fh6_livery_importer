from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from operator import attrgetter
from pathlib import Path
from time import sleep

from dedupe_liveries import CHUNK_SIZE, LiveryFiles, check_path, locked_manifest, write_report
from livery_cache_lock import cache_guard, path_digest
from livery_navigation import game_running
from livery_paths import DEFAULT_BACKUP_ROOT, ImportBlocked, SaveLocation, app_data_root, is_link, validate_paths
from livery_positions import layout_snapshot
from unpack_liveries import REQUIRED_FILES, UNIT_PATTERN


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def check_game_closed() -> None:
    try:
        running = game_running()
    except OSError as error:
        raise ImportBlocked(f"无法确认 FH6 是否已关闭：{error}") from error
    if running:
        raise ImportBlocked("请先关闭 FH6，再新建审核批次或写入存档。")


def entry_id(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino]


SIGNATURE_FIELDS = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
signature = attrgetter(*SIGNATURE_FIELDS)


def rename_new(source: Path, target: Path) -> None:
    """Publish a complete directory atomically and fail even if the target is empty."""
    if os.name == "nt":
        os.rename(source, target)
    elif sys.platform == "linux":
        rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
        if rename is None:
            raise ImportBlocked("此系统无法以不覆盖的方式提交目录。")
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:  # AT_FDCWD, RENAME_NOREPLACE
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(target))
    else:
        raise ImportBlocked("此系统无法以不覆盖的方式提交目录。")


def occupied_path(directory: Path, name: str) -> Path | None:
    return next((entry for entry in directory.iterdir() if entry.name.casefold() == name.casefold()), None)


def snapshot(root: Path, *, allow_links: bool = False, literal_links: bool = False) -> tuple[dict, dict]:
    entries, signatures = {}, {}

    def visit(path: Path) -> None:
        info = path.lstat()
        key = path.relative_to(root).as_posix()
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            if path == root or not (allow_links or literal_links):
                raise ImportBlocked(f"备份目录包含无法复制的链接：{path}")
            entries[key] = {"type": "link", "target": os.readlink(path), "junction": path.is_junction()}
            if not literal_links:
                target = path.resolve(strict=True)
                if not target.is_relative_to(root):
                    raise ImportBlocked(f"账号目录包含指向外部的链接：{path}")
                entries[key].update(relative_target=target.relative_to(root).as_posix(), directory=target.is_dir())
        elif stat.S_ISDIR(info.st_mode):
            entries[key] = {"type": "directory"}
            for child in sorted(path.iterdir()):
                visit(child)
        elif stat.S_ISREG(info.st_mode):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            entries[key] = {"type": "file", "size": info.st_size, "sha256": digest}
        else:
            raise ImportBlocked(f"账号目录包含无法备份的项目：{path}")
        signatures[key] = signature(info)
        if signature(path.lstat()) != signatures[key]:
            raise ImportBlocked(f"读取期间存档发生变化：{path}")

    visit(root)
    return entries, signatures


def plan_token(queue: list[dict]) -> str:
    entries = [(item["id"], item["sha256"], item.get("old_directory"), item.get("old_sha256")) for item in queue]
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


class OldVersionChanged(ImportBlocked):
    pass


def old_version_problem(name: str, expected, actual: dict | None) -> str | None:
    match = UNIT_PATTERN.fullmatch(name) if isinstance(name, str) else None
    if not match or match[1] != name:
        return "记录中的旧版目录名无效。"
    if not isinstance(expected, dict) or expected.keys() != set(REQUIRED_FILES):
        return "原标记缺少完整的三件套摘要。"
    if actual is None:
        return "当前存档中已找不到或无法读取这个旧版。"
    if actual != expected:
        return "当前存档的同名目录与原标记的三件套摘要不符。"
    return None


def verify_old_version(save_root: Path, name: str, expected) -> None:
    actual = None
    match = UNIT_PATTERN.fullmatch(name) if isinstance(name, str) else None
    if match and match[1] == name:
        try:
            directory = save_root / name
            check_path(directory, directory=True)
            actual = LiveryFiles(directory).sha256
        except (OSError, ValueError):
            pass
    if error := old_version_problem(name, expected, actual):
        raise OldVersionChanged(f"{name}：{error}")


class SaveAccount:
    def __init__(self, save_root: Path, backup_root: Path, location: SaveLocation, operation: str, *,
                 cache_kind: str = "batch", staging: Path | None = None):
        self.save_root = save_root
        self.location = location
        self.account = location.account
        self.account_key = path_digest(self.account)
        self.backup_root = backup_root.resolve()
        self.account_backup = self.backup_root / self.account_key
        self.backup = self.backup_root / "snapshots" / self.account_key / operation
        self.operation = operation
        self.cache_kind = cache_kind
        self.staging = staging
        self.account_state = app_data_root().resolve() / "accounts" / self.account_key
        self.restore_pending = self.account_state / "restore-pending.json"
        self.author_pending = self.account_state / "author-pending.json"

    def legacy_account_files(self, suffix: str) -> tuple[Path, ...]:
        roots = dict.fromkeys((DEFAULT_BACKUP_ROOT.resolve(), self.backup_root))
        return tuple(root / f"{self.account_key}.{suffix}" for root in roots)

    def pending_restore_path(self) -> Path | None:
        paths = [path for path in (self.restore_pending, *self.legacy_account_files("restore-pending.json"))
                 if path.exists(follow_symlinks=False)]
        if len(paths) > 1:
            raise ImportBlocked("发现多条未完成的恢复记录，请先核对各备份目录。")
        return paths[0] if paths else None

    def check_sync(self) -> None:
        if not self.location.is_copy:
            check_path(self.account.parent, directory=True)
            for folder in self.account.parent.iterdir():
                if not folder.name.casefold().startswith("t_"):
                    continue
                try:
                    info = folder.lstat()
                except FileNotFoundError:
                    continue
                if is_link(info) or stat.S_ISDIR(info.st_mode):
                    raise ImportBlocked(f"存档正在同步，请等待同步目录消失后重试：{folder}")

    def check_write(self) -> None:
        check_game_closed()
        try:
            self.check_sync()
        except ImportBlocked:
            raise
        except (OSError, ValueError) as error:
            raise ImportBlocked(f"无法确认存档同步状态：{error}") from error

    @property
    def save_path(self) -> Path:
        return self.location.path

    def active_save_root(self) -> Path:
        return self.location.active_root()

    def read_layout_snapshot(self) -> tuple[Path, str]:
        try:
            return layout_snapshot(self.location)
        except (OSError, ValueError) as error:
            if self.pending_restore_path() is not None:
                raise ImportBlocked("存档恢复未完成，当前账号路径暂不可读取。") from error
            raise

    def check_idle(self) -> None:
        self.check_write()
        check_path(self.account, directory=True)
        if self.active_save_root() != self.save_root:
            raise ImportBlocked("当前存档版本已切换，请以当前存档重新查重和审核后再写入。")

    @contextmanager
    def locked_account(self):
        validate_paths(backup=self.backup_root, staging=self.staging, save=self.account, state=self.account_state)
        self.account_state.mkdir(parents=True, exist_ok=True)
        check_path(self.account_state, directory=True)
        if self.account_state.resolve(strict=True) != self.account_state:
            raise ImportBlocked(f"账号状态目录不能经过联接：{self.account_state}")
        lock = self.account_state / "account.lock"
        try:
            with lock.open("xb"):
                pass
        except FileExistsError:
            pass
        with ExitStack() as stack:
            try:
                stack.enter_context(locked_manifest(lock))
                for legacy in self.legacy_account_files("lock"):
                    if legacy.exists(follow_symlinks=False):
                        stack.enter_context(locked_manifest(legacy))
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN) and error.filename is None:
                    raise ImportBlocked("同一存档正在执行另一次操作，请稍后重试。") from error
                raise
            yield

    def verify_backup(self, backup: Path) -> dict:
        check_path(backup, directory=True)
        manifest = backup / "manifest.json"
        check_path(manifest)
        report = json.loads(manifest.read_bytes())
        if report.get("schema_version") != 1 or report.get("account_root") != str(self.account):
            raise ImportBlocked("全量备份清单与当前账号目录不匹配。")
        if backup != self.account_backup and (report.get("batch_id"), report.get("save_root")) != (
            self.operation, str(self.save_root),
        ):
            raise ImportBlocked("全量备份清单与当前批次或审核时的存档版本不匹配。")
        entries, _ = snapshot(backup / "files")
        expected = {path: entry for path, entry in report["entries"].items() if entry["type"] != "link"}
        if entries != expected:
            raise ImportBlocked("全量备份校验失败，文件或目录结构与清单不匹配。")
        return report

    def check_no_pending_restore(self) -> None:
        if self.pending_restore_path() is not None:
            raise ImportBlocked("存档还有未完成的恢复，请先继续或撤回恢复。")

    def check_no_pending_author(self) -> None:
        if self.author_pending.exists(follow_symlinks=False):
            raise ImportBlocked("存档还有未完成的作者修改，请打开「修改存档涂装作者」继续处理。")

    def backup_before_scan(self, *, progress=None) -> Path:
        with self.locked_account():
            self.check_no_pending_restore()
            self.check_no_pending_author()
            self.create_backup(progress=progress)
        return self.backup / "manifest.json"

    def create_backup(self, *, progress=None) -> None:
        self.check_idle()
        self.backup_root.mkdir(parents=True, exist_ok=True)
        check_path(self.backup_root, directory=True)
        for directory in (self.backup.parent.parent, self.backup.parent):
            directory.mkdir(exist_ok=True)
            check_path(directory, directory=True)
        with cache_guard(self.backup):
            # The published snapshot inherits the same permissions as its final parent on Windows.
            pending = self.backup.parent / f".fh6-backup-{uuid.uuid4().hex[:12]}"
            pending.mkdir()
            try:
                self.prepare_backup(pending, progress)
                self.publish_backup(pending)
            except BaseException:
                shutil.rmtree(pending, ignore_errors=True)
                raise

    def publish_backup(self, pending: Path) -> None:
        # Windows can deny a directory rename while a reader has a child file open.
        delays = iter((0.05, 0.1, 0.2, 0.4, 0.8, 1.6))
        while True:
            try:
                rename_new(pending, self.backup)
                return
            except OSError as error:
                delay = next(delays, None)
                if delay is None or getattr(error, "winerror", None) not in (5, 32, 33):
                    if not isinstance(error, PermissionError):
                        raise
                    raise ImportBlocked(
                        f"全量备份已校验，但无法在备份目录内完成重命名。{self.backup.parent}\n{error}"
                    ) from error
                sleep(delay)
                self.check_idle()

    def prepare_backup(self, pending: Path, progress) -> None:
        before, before_signatures = snapshot(self.account, allow_links=True)
        self.check_idle()
        total = sum(entry["type"] == "file" for entry in before.values())
        copied = 0
        if progress is not None:
            progress(copied, total)
        for relative, entry in before.items():
            target = pending / "files" / relative
            if entry["type"] == "directory":
                target.mkdir()
            elif entry["type"] == "file":
                source = self.account / relative
                if signature(check_path(source)) != before_signatures[relative]:
                    raise ImportBlocked(f"备份期间存档发生变化：{source}")
                shutil.copyfile(source, target)
                copied += 1
                if progress is not None:
                    progress(copied, total)
        write_report(pending / "manifest.json", {
            "schema_version": 1, "account_root": str(self.account), "created_at": utc_now(),
            "batch_id": self.operation, "save_root": str(self.save_root),
            "entries": before,
            **({"operation_kind": self.cache_kind} if self.cache_kind != "batch" else {}),
        }, durable=True)
        if self.verify_backup(pending)["entries"] != before:
            raise ImportBlocked("全量备份清单与已读取的存档结构不匹配。")
        after, after_signatures = snapshot(self.account, allow_links=True)
        self.check_idle()
        if before != after or before_signatures != after_signatures:
            raise ImportBlocked("备份期间存档发生变化，请待同步完成后重试。")


class SaveImporter(SaveAccount):
    def __init__(self, batch: Path, save_root: Path, identity: dict, backup_root: Path, location: SaveLocation, *,
                 backup_required: bool = False):
        super().__init__(save_root, backup_root, location, batch.name, staging=batch)
        self.batch = batch
        self.journal_path = batch / "import.json"
        self.identity = {**identity, "account_root": str(self.account)}
        self.backup_required = backup_required

    def backup_manifest(self, journal: dict) -> Path | None:
        if recorded := journal.get("backup_manifest"):
            manifest = Path(recorded)
            if manifest not in (self.backup / "manifest.json", self.account_backup / "manifest.json"):
                raise ImportBlocked("导入记录关联的全量备份路径无效。")
            return manifest
        if self.backup_required or self.backup.exists(follow_symlinks=False):
            return self.backup / "manifest.json"
        return None

    def load(self) -> dict:
        if not self.journal_path.exists(follow_symlinks=False):
            return {**self.identity, "backup_manifest": None, "entries": {}}
        check_path(self.journal_path)
        journal = json.loads(self.journal_path.read_bytes())
        if any(journal.get(key) != value for key, value in self.identity.items()):
            raise ImportBlocked("导入记录与本批次或存档不匹配。")
        for entry in journal["entries"].values():
            match = UNIT_PATTERN.fullmatch(entry["target_name"])
            if not match or match[1] != entry["target_name"]:
                raise ImportBlocked("导入记录包含无效的目标目录。")
        return journal

    def record(self, journal: dict, entry: dict, status: str, **details) -> None:
        entry.update(status=status, updated_at=utc_now(), **details)
        write_report(self.journal_path, journal, durable=True)

    def reconcile(self, journal: dict) -> None:
        for entry in journal["entries"].values():
            if entry["status"] != "ready":
                continue
            target = self.save_root / entry["target_name"]
            try:
                info = check_path(target, directory=True)
            except (FileNotFoundError, ValueError):
                continue
            if entry_id(info) != entry["directory_id"] or self.temporary_path(entry).exists(follow_symlinks=False):
                continue
            warning = None
            try:
                self.verify_livery(target, entry["sha256"])
            except (OSError, ValueError):
                warning = "提交后目标内容已发生变化，请核对存档。"
            self.record(journal, entry, "committed", error=warning)

    def temporary_path(self, entry: dict) -> Path:
        token = entry["temporary_id"]
        if uuid.UUID(hex=token).hex != token:
            raise ImportBlocked("导入记录的临时目录编号无效。")
        root = self.backup_root if entry["temporary_in_backup"] else self.account.parent
        return root / f".fh6-import-{token}"

    def verify_livery(self, directory: Path, expected: dict) -> None:
        check_path(directory, directory=True)
        if {file.name for file in directory.iterdir()} != set(REQUIRED_FILES) or LiveryFiles(directory).sha256 != expected:
            raise ImportBlocked(f"涂装文件校验失败：{directory}")

    def copy_livery(self, source: Path, temporary: Path) -> None:
        check_path(source.parent, directory=True)
        check_path(source, directory=True)
        for name in REQUIRED_FILES:
            self.check_idle()
            check_path(source / name)
            with (source / name).open("rb") as original, (temporary / name).open("xb") as copy:
                while block := original.read(CHUNK_SIZE):
                    self.check_idle()
                    copy.write(block)
                copy.flush()
                os.fsync(copy.fileno())

    def clean_temporary(self, entry: dict) -> None:
        temporary = self.temporary_path(entry)
        if not temporary.exists(follow_symlinks=False):
            return
        self.check_idle()
        info = check_path(temporary, directory=True)
        if entry["directory_id"] is not None and entry_id(info) != entry["directory_id"]:
            raise ImportBlocked(f"上次导入的临时目录已被替换：{temporary}")
        files = list(temporary.iterdir())
        for file in files:
            if file.name not in REQUIRED_FILES:
                raise ImportBlocked(f"上次导入的临时目录含有额外文件：{file}")
            check_path(file)
        for file in files:
            self.check_idle()
            file.unlink()
        self.check_idle()
        temporary.rmdir()

    def commit(self, journal: dict, queue: list[dict]) -> dict | None:
        with cache_guard(self.batch, self.backup, self.account_backup), self.locked_account():
            self.check_no_pending_restore()
            self.check_no_pending_author()
            self.check_idle()
            for item in queue:
                if item.get("old_directory") and journal["entries"].get(item["id"], {}).get("status") != "committed":
                    verify_old_version(self.save_root, item["old_directory"], item.get("old_sha256"))
            manifest = self.backup_manifest(journal)
            if manifest is None:
                self.create_backup()
                manifest = self.backup / "manifest.json"
            else:
                self.verify_backup(manifest.parent)
                self.check_idle()
            journal["backup_manifest"] = str(manifest)
            journal["backup_root"] = str(self.backup_root)
            for item in queue:
                entry = journal["entries"].get(item["id"])
                if entry and entry["status"] == "committed":
                    continue
                self.check_idle()
                if entry:
                    self.clean_temporary(entry)
                target = self.save_root / item["target_name"]
                entry = {
                    "id": item["id"], "name": item["name"], "target_name": target.name, "target_path": str(target),
                    "author": item.get("author"),
                    "sha256": item["sha256"], "sources": item["sources"], "author_edit": item.get("author_edit"),
                    "old_directory": item.get("old_directory"), "old_sha256": item.get("old_sha256"),
                    "temporary_id": uuid.uuid4().hex,
                    "temporary_in_backup": self.backup_root.stat().st_dev == self.save_root.stat().st_dev,
                    "directory_id": None,
                }
                journal["entries"][item["id"]] = entry
                if occupied_path(self.save_root, target.name) is not None:
                    self.record(journal, entry, "conflict", error=f"存档已存在目标目录：{target.name}")
                    return entry
                self.record(journal, entry, "copying")
                temporary = self.temporary_path(entry)
                try:
                    self.check_idle()
                    if temporary.parent.stat().st_dev != self.save_root.stat().st_dev:
                        raise ImportBlocked("找不到与目标存档同卷的临时目录，无法安全提交。")
                    temporary.mkdir()
                    self.record(journal, entry, "copying", directory_id=entry_id(check_path(temporary, directory=True)))
                    if not entry["directory_id"][1]:
                        raise ImportBlocked("此文件系统无法辨识临时目录，不能安全提交。")
                    self.copy_livery(self.batch / item["staged_path"], temporary)
                    self.verify_livery(temporary, entry["sha256"])
                    self.record(journal, entry, "ready", error=None)
                    if occupied_path(self.save_root, target.name) is not None:
                        raise FileExistsError(target)
                    self.check_idle()
                    if entry["old_directory"]:
                        verify_old_version(self.save_root, entry["old_directory"], entry["old_sha256"])
                        self.check_idle()
                    rename_new(temporary, target)
                except (OSError, ValueError) as error:
                    conflict = occupied_path(self.save_root, target.name) is not None
                    self.record(journal, entry, "conflict" if conflict else "failed", error=str(error))
                    if not conflict:
                        raise
                    self.clean_temporary(entry)
                    return entry
                self.record(journal, entry, "committed", error=None)
        return None
