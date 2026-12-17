from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from collections import OrderedDict
from pathlib import Path
from threading import Lock

import livery_generation
from dedupe_liveries import write_report
from import_liveries import SaveAccount, entry_id, rename_new, snapshot, utc_now
from livery_cache_lock import cache_guard
from livery_metadata import (
    author_change, author_diagnostics, author_digests, author_key, parse_header, read_bounded, read_car_names,
    read_header, replace_bytes, save_authors,
    verify_author_change, with_author,
)
from livery_paths import ImportBlocked, SaveLocation, check_path
from livery_positions import read_game_layout
from livery_vinyls import MAX_LIVERY_BYTES, read_livery_payload, verify_livery_author, with_livery_author
from restore_liveries import directory_id, token_for
from unpack_liveries import UNIT_PATTERN


AUTHOR_OPERATION = re.compile(r"author-[0-9a-f]{32}")
MAX_THUMBNAIL = 16 * 1024 * 1024

# Tools are recreated per HTTP request. Keep only small summaries, never raw saves or trees.
_summaries: OrderedDict[tuple[int, bytes, tuple[int, int]], tuple[str, dict]] = OrderedDict()
_summary_lock = Lock()
_analysis_locks = [Lock() for _ in range(32)]


def body_summary(raw: bytes, carid: int, *, detailed: bool, expected: str | None = None) -> tuple[bytes, str, dict]:
    digest = hashlib.sha256(raw).digest()
    if expected is not None and digest.hex() != expected:
        raise ValueError("纹饰内容已变化，请重新读取存档。")
    # A detail click can overlap the background scan. Never hold the LRU lock during a tree walk.
    if detailed:
        with _analysis_locks[digest[0] % len(_analysis_locks)]:
            return _body_summary(raw, carid, digest, detailed=True)
    return _body_summary(raw, carid, digest, detailed=False)


def _body_summary(raw: bytes, carid: int, digest: bytes, *, detailed: bool) -> tuple[bytes, str, dict]:
    key = (carid, digest, livery_generation.version())
    with _summary_lock:
        cached = _summaries.get(key)
        if cached and (not detailed or "generation" in cached[1]):
            _summaries.move_to_end(key)
            return digest, *cached
    payload = read_livery_payload(raw, carid)
    summary = payload.metadata()
    if detailed:
        try:
            vinyls, summary["generation"] = payload.analyze(fingerprints=False)
            summary.update(vinyls.statistics())
        except ValueError as error:
            summary["tree_error"] = str(error)
            summary["generation"] = livery_generation.unavailable(str(error))
    with _summary_lock:
        if detailed or key not in _summaries:
            _summaries[key] = payload.author_identity, summary
        if len(_summaries) > 2048:
            _summaries.popitem(last=False)
        return digest, *_summaries[key]


def read_json_record(path: Path, default):
    if not path.exists(follow_symlinks=False):
        return default
    check_path(path)
    return json.loads(path.read_bytes())


class SaveAuthorTool:
    def __init__(self, location: SaveLocation, backup: Path, cars_json: Path | None = None,
                 cars_cdn_url: str | None = None):
        self.location = location
        self.root = location.active_root()
        self.backup_root = backup
        self.cars_json = cars_json
        self.cars_cdn_url = cars_cdn_url

    def account(self, operation: str = "") -> SaveAccount:
        return SaveAccount(self.root, self.backup_root, self.location, operation, cache_kind="author")

    def root_id(self) -> list[int]:
        if self.location.active_root() != self.root:
            raise ImportBlocked("当前存档版本已切换，请重新读取涂装。")
        info = entry_id(check_path(self.root, directory=True))
        if not info[1]:
            raise ImportBlocked("无法识别当前 ContainersRoot 目录。")
        return info

    def open(self, operation: str, progress) -> dict:
        if not isinstance(operation, str) or not AUTHOR_OPERATION.fullmatch(operation):
            raise ImportBlocked("无效的作者工具会话编号。")
        account = self.account(operation)
        with cache_guard(account.backup), account.locked_account():
            account.check_no_pending_restore()
            account.check_idle()
            recovery = None
            if record := read_json_record(account.author_pending, None):
                recovery = self.finish(account, record)
            root_id = self.root_id()
            progress("backup")
            if account.backup.exists(follow_symlinks=False):
                account.verify_backup(account.backup)
            else:
                account.create_backup(progress=lambda count, total: progress("backup", count=count, total=total))
            account.check_idle()
            if self.root_id() != root_id:
                raise ImportBlocked("当前存档已变化，请重新读取并备份存档。")
            manifest = account.backup / "manifest.json"
            return {"id": operation, "version": token_for(str(self.root), root_id),
                    "backup_manifest": str(manifest), "backup_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                    "recovery": recovery}

    def session_backup(self, session: dict | None, root_id: list[int]) -> Path:
        if (not session or session["version"] != token_for(str(self.root), root_id)):
            raise ImportBlocked("存档或版本已变化，请重新进入工具并备份当前存档。")
        backup = self.account(session["id"]).backup
        manifest = backup / "manifest.json"
        if str(manifest) != session["backup_manifest"]:
            raise ImportBlocked("备份根目录已变化，请重新进入工具。")
        try:
            for directory in (backup.parent.parent, backup.parent, backup):
                check_path(directory, directory=True)
            check_path(manifest)
            digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        except (OSError, ValueError) as error:
            raise ImportBlocked(f"本次全量备份无法读取，请重新进入工具。\n{manifest}") from error
        if digest != session["backup_sha256"]:
            raise ImportBlocked("本次全量备份清单已变化，请重新进入工具。")
        return manifest

    def row_id(self, target: Path, root_id: list[int]) -> str:
        info = entry_id(check_path(target, directory=True))
        if not info[1]:
            raise ImportBlocked("无法识别涂装目录。")
        return f"{target.name}.{token_for(str(self.root), root_id, target.name, info)}"

    def target(self, key: str) -> tuple[Path, int]:
        if not isinstance(key, str):
            raise ImportBlocked("无效的涂装标识。")
        name, separator, _ = key.rpartition(".")
        match = UNIT_PATTERN.fullmatch(name)
        if not separator or not match:
            raise ImportBlocked("无效的涂装标识。")
        target = self.root / name
        if key != self.row_id(target, self.root_id()):
            raise ImportBlocked("涂装目录或存档版本已变化，请刷新列表。")
        return target, int(match[2])

    def list(self) -> dict:
        recovery, error = None, None
        account = self.account()
        if account.author_pending.exists(follow_symlinks=False):
            try:
                recovery = self.recover(account)
            except (OSError, ValueError, KeyError) as failure:
                error = f"作者修改中断，暂时无法恢复。{failure}"
        root_id = self.root_id()
        try:
            names, car_error = read_car_names(self.cars_json, self.cars_cdn_url), None
        except (OSError, ValueError) as failure:
            names, car_error = {}, f"车型表读取失败。{failure}"
        rows = []
        matching_bodies = {}
        for target in sorted(self.root.iterdir()):
            match = UNIT_PATTERN.fullmatch(target.name)
            if not match:
                continue
            carid = int(match[2])
            issues = []
            row = {"directory": target.name, "carid": match[2], "car": names.get(carid),
                   "author": None, "author_issues": issues}
            try:
                row["id"] = self.row_id(target, root_id)
            except (OSError, ValueError) as failure:
                issues.append(f"无法读取涂装目录（{failure}）")
                row["generation"] = livery_generation.unavailable(str(failure))
                row["read_error"] = True
            else:
                _, fields = self.read_fields(target, carid)
                if "body" in fields:
                    matching_bodies.setdefault(fields["body_sha256"], []).append(row)
                try:
                    check_path(target / "bigThumb.webp")
                    row["thumbnail"] = True
                except (OSError, ValueError):
                    row["thumbnail"] = False
                row.update(name=fields["name"], author=fields["author"], diagnostics=fields["diagnostics"],
                           body_sha256=fields.get("body_sha256"), generation=fields["generation"],
                           read_error=bool(fields["errors"]),
                           game_date=fields.get("game_date"), layers=fields.get("body", {}).get("stored_layers"))
                if fields["author"] is not None and author_key(fields["author"]) is None:
                    row["author"] = ""
                    issues.append("作者显示名为空")
                identity, body_identity = fields["identity"], fields["body_identity"]
                if identity is not None and body_identity is not None and identity != body_identity:
                    issues.append("header 与 C_livery 的作者身份字段不一致")
                for name in ("header", "C_livery"):
                    if name in fields["errors"]:
                        issues.append(f"{name} 读取异常（{fields['errors'][name]}）")
            rows.append(row)
        for matches in matching_bodies.values():
            for row in matches:
                row["other_identical_bodies"] = len(matches) - 1
        if self.root_id() != root_id:
            raise ImportBlocked("当前存档已变化，请重新读取涂装。")
        return {"save_root": str(self.root), "version": token_for(str(self.root), root_id),
                "account": str(self.location.account), "rows": rows,
                "recovery": recovery, "error": error, "car_error": car_error}

    def generation_batch(self, targets: list) -> dict:
        """Analyze a bounded page of rows from a particular list snapshot, without opening a write session."""
        if not isinstance(targets, list) or not 1 <= len(targets) <= 24:
            raise ValueError("每次请选择 1 至 24 份涂装。")
        results = {}
        for item in targets:
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                    or not isinstance(item.get("body_sha256"), str)
                    or not re.fullmatch("[0-9a-f]{64}", item["body_sha256"])):
                raise ValueError("涂装标识或正文摘要无效。")
            key = item["id"]
            try:
                target, carid = self.target(key)
                raw = read_bounded(target / "C_livery", MAX_LIVERY_BYTES)
                _, _, summary = body_summary(raw, carid, detailed=True, expected=item["body_sha256"])
                self.target(key)
                results[key] = summary["generation"]
            except (OSError, ValueError) as error:
                results[key] = livery_generation.unavailable(str(error))
        return {"results": results}

    def read_fields(self, target: Path, carid: int, *, detailed: bool = False,
                    flat: bool = False) -> tuple[dict, dict]:
        def part(name: str) -> Path:
            return target.with_name(f"{target.name}.{name}") if flat else target / name

        raw, fields = {}, {"name": None, "author": None, "identity": None, "body_identity": None,
                           "asset_id": None, "errors": {}}
        try:
            raw["header"] = read_header(part("header"))
            header = parse_header(raw["header"])
            fields.update(header.card_fields(), identity=header.author_identity)
            if header.kind != 3:
                fields["errors"]["header"] = "仅支持修改普通车辆涂装。"
            if header.error:
                if header.author is None:
                    fields["errors"]["author"] = header.error
                fields["errors"]["header"] = header.error
            if header.carid != carid or header.asset_id is None:
                fields["errors"].setdefault("header", "header 的车型编号或资源标识无法与目录核对。")
        except (OSError, ValueError) as failure:
            fields["errors"]["header"] = str(failure)
        try:
            raw["C_livery"] = read_bounded(part("C_livery"), MAX_LIVERY_BYTES)
            digest, fields["body_identity"], summary = body_summary(raw["C_livery"], carid, detailed=detailed)
            fields["body_sha256"] = digest.hex()
            fields["body"] = summary.copy()
            fields["generation"] = fields["body"].pop("generation", None)
        except (OSError, ValueError) as failure:
            fields["errors"]["C_livery"] = str(failure)
            fields["generation"] = livery_generation.unavailable(str(failure))
        fields["diagnostics"] = author_diagnostics(fields["author"], fields["identity"], fields["body_identity"])
        if len(raw) == 2:
            fields["pair_bytes"] = sum(map(len, raw.values()))
        return raw, fields

    @staticmethod
    def values(fields: dict) -> dict:
        return {"name": fields["author"], "identity": fields["identity"], "body_identity": fields["body_identity"]}

    def detail(self, key: str) -> dict:
        target, carid = self.target(key)
        _, fields = self.read_fields(target, carid, detailed=True)
        fields["position"] = read_game_layout(self.root)[1].get(target.name)
        self.target(key)
        head = self.history(self.account())["heads"].get(str(target))
        fields.update(editable=not fields["errors"], undoable=bool(head),
                      path=str(target), directory=target.name)
        try:
            check_path(target / "bigThumb.webp")
        except (OSError, ValueError) as failure:
            fields["errors"]["thumbnail"] = str(failure)
        return fields

    def thumbnail(self, key: str) -> bytes:
        target, _ = self.target(key)
        data = read_bounded(target / "bigThumb.webp", MAX_THUMBNAIL)
        self.target(key)
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            raise ValueError("bigThumb.webp 格式无效。")
        return data

    def authors(self) -> dict:
        root_id = self.root_id()
        authors, failures = save_authors(self.root)
        if self.root_id() != root_id:
            raise ImportBlocked("当前存档已变化，请重新读取作者。")
        return {"authors": authors, "failures": failures}

    def history(self, account: SaveAccount) -> dict:
        if account.account_state.exists(follow_symlinks=False):
            check_path(account.account_state, directory=True)
            if account.account_state.resolve(strict=True) != account.account_state:
                raise ImportBlocked("账号状态目录已变化。")
        return read_json_record(account.account_state / "author-history.json", {"events": {}, "heads": {}})

    def plan(self, account: SaveAccount, key: str, action: str, author: dict | None,
             session: dict | None) -> tuple[dict, dict, dict, dict]:
        account.check_idle()
        target, carid = self.target(key)
        current, signatures = snapshot(target)
        raw, fields = self.read_fields(target, carid)
        if fields["errors"]:
            raise ImportBlocked("\n".join(f"{name}（{error}）" for name, error in fields["errors"].items()))
        digests = author_digests(raw)
        if any(current.get(name, {}).get("sha256") != digest for name, digest in digests.items()):
            raise ImportBlocked("读取期间涂装发生变化，请刷新后重新预览。")
        root_id = self.root_id()
        if key != self.row_id(target, root_id):
            raise ImportBlocked("涂装目录已被替换，请刷新列表。")

        backup_manifest = self.session_backup(session, root_id) if action == "change" else None
        history = self.history(account)
        head = history["heads"].get(str(target))
        before = self.values(fields)
        same_target = bool(head and head["directory_id"] == list(signatures["."][:2])
                           and head["root_id"] == root_id and head["asset_id"] == fields["asset_id"])
        if action == "undo":
            if not head:
                raise ImportBlocked("这份涂装没有可撤销的作者修改。")
            if not same_target:
                raise ImportBlocked("同名涂装目录、存档版本或资源标识已变化，无法核对撤销目标。")
            event = history["events"][head["event"]]
            if before != event["after"]:
                raise ImportBlocked(
                    f"作者已被外部改写。当前值为 {before['name']!r} | header {before['identity']} | "
                    f"C_livery {before['body_identity']}，上次写入值为 {event['after']['name']!r} | "
                    f"header {event['after']['identity']} | C_livery {event['after']['body_identity']}。"
                )
            after, previous = event["before"], event["previous"]
        elif action == "change":
            try:
                manual = isinstance(author, dict) and (author.get("scope") == "name" or "manual_identity" in author)
                after = author_change(before, author, [] if manual else self.authors()["authors"])
            except ValueError as error:
                raise ImportBlocked(str(error)) from error
            previous = (head["event"] if same_target and history["events"][head["event"]]["after"] == before
                        else None)
        else:
            raise ImportBlocked("无效的作者操作。")

        prepared = {
            "header": with_author(raw["header"], {"name": after["name"], "identity": after["identity"]}),
            "C_livery": with_livery_author(raw["C_livery"], carid, after["body_identity"]),
        }
        verify_author_change(raw["header"], prepared["header"], {"name": after["name"], "identity": after["identity"]})
        verify_livery_author(raw["C_livery"], prepared["C_livery"], carid, after["body_identity"])
        expected = {**current, **{name: {"type": "file", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                                 for name, data in prepared.items()}}
        plan = {
            "id": account.operation, "action": action, "key": key, "target": str(target), "name": fields["name"],
            "account": str(account.account), "save_root": str(self.root), "root_id": root_id, "carid": carid,
            "asset_id": fields["asset_id"], "before": before, "after": after, "previous": previous,
            "before_id": list(signatures["."][:2]), "before_sha256": digests, "after_sha256": author_digests(prepared),
            "source_token": token_for(current, signatures), "before_tree": token_for(current),
            "after_tree": token_for(expected), "no_change": before == after,
            "backup_scope": str(account.account) if action == "change" else None,
            "backup_manifest": str(backup_manifest) if backup_manifest else None,
            "save_is_copy": self.location.is_copy,
        }
        if action == "change":
            plan["scope"] = author.get("scope", "both")
        plan["token"] = token_for(plan)
        return plan, current, expected, prepared

    def preview(self, key: str, action: str, author: dict | None, *, session: dict | None = None) -> dict:
        account = self.account("author-" + uuid.uuid4().hex)
        account.check_no_pending_restore()
        account.check_no_pending_author()
        return self.plan(account, key, action, author, session)[0]

    def start(self, operation: str, token: str, key: str, action: str, author: dict | None, progress,
              *, session: dict | None = None) -> dict:
        if not isinstance(operation, str) or not AUTHOR_OPERATION.fullmatch(operation):
            raise ImportBlocked("无效的作者操作编号。")
        account = self.account(operation)
        guarded = (self.account(session["id"]).backup,) if action == "change" and session else ()
        with cache_guard(*guarded), account.locked_account():
            account.check_no_pending_restore()
            record = read_json_record(account.author_pending, None)
            if record is not None:
                if (record["id"], record["token"]) != (operation, token):
                    raise ImportBlocked("存档还有未完成的作者操作，请刷新列表继续处理。")
                return self.finish(account, record)
            if event := self.history(account)["events"].get(operation):
                if event["token"] != token:
                    raise ImportBlocked("此编号已用于另一笔作者操作。")
                return event
            plan, current, expected, prepared = self.plan(account, key, action, author, session)
            if plan["token"] != token:
                raise ImportBlocked("存档、作者历史或备份位置已变化，请重新预览。")
            if plan["no_change"]:
                return plan
            record = {**plan, "phase": "preparing", "created_at": utc_now()}
            work = self.work_path(record)
            write_report(account.author_pending, record, durable=True)
            try:
                progress("verify")
                target = self.bound_target(account, record)
                self.check_source(target, record)
                account.check_idle()
                work.mkdir()
                record["work_id"] = directory_id(work)
                write_report(account.author_pending, record, durable=True)
                replacement = work / "replacement"
                account.check_idle()
                replacement.mkdir()
                for name, info in current.items():
                    if name == ".":
                        continue
                    account.check_idle()
                    if info["type"] == "directory":
                        check_path(target / name, directory=True)
                        (replacement / name).mkdir()
                    else:
                        check_path(target / name)
                        shutil.copy2(target / name, replacement / name)
                for name, data in prepared.items():
                    if current[name] != expected[name]:
                        account.check_idle()
                        replace_bytes(replacement / name, data)
                if snapshot(replacement)[0] != expected:
                    raise ImportBlocked("写入后的涂装校验失败，发现作者字段以外的内容发生变化。")
                record["after_id"] = directory_id(replacement)
                if not record["after_id"][1]:
                    raise ImportBlocked("无法核对待提交涂装的目录身份。")
                self.check_source(self.bound_target(account, record), record)
                record["phase"] = "replacing"
                write_report(account.author_pending, record, durable=True)
            except Exception:
                self.complete(account, record, "aborted")
                raise
            progress("write")
            return self.finish(account, record)

    def bound_target(self, account: SaveAccount, record: dict) -> Path:
        account.check_idle()
        target = Path(record["target"])
        if (record["account"] != str(account.account) or record["save_root"] != str(self.root)
                or self.root_id() != record["root_id"] or target.parent != self.root
                or not UNIT_PATTERN.fullmatch(target.name)):
            raise ImportBlocked("当前存档版本或涂装路径已变化，无法继续作者操作。")
        return target

    def check_source(self, target: Path, record: dict) -> None:
        if token_for(*snapshot(target)) != record["source_token"]:
            raise ImportBlocked("涂装在确认后发生变化，请重新预览。")

    def work_path(self, record: dict) -> Path:
        if not AUTHOR_OPERATION.fullmatch(record["id"]):
            raise ImportBlocked("作者操作记录的编号无效。")
        root = Path(record["save_root"])
        self.location.verify_binding(root)
        if root.resolve(strict=True) != root or directory_id(root) != record["root_id"]:
            raise ImportBlocked(f"作者操作的 ContainersRoot 目录已变化。{root}")
        return root / (".fh6-" + record["id"])

    def recover(self, account: SaveAccount) -> dict | None:
        with account.locked_account():
            if (record := read_json_record(account.author_pending, None)) is None:
                return None
            account.check_no_pending_restore()
            return self.finish(account, record)

    def finish(self, account: SaveAccount, record: dict) -> dict:
        account.check_write()
        if record["account"] != str(account.account):
            raise ImportBlocked("作者操作记录与所选账号不匹配。")
        past = self.history(account)["events"].get(record["id"])
        if past:
            self.remove_work(account, record)
            account.author_pending.unlink()
            return past
        if record["phase"] == "preparing":
            return self.complete(account, record, "aborted")
        if record["phase"] != "replacing":
            raise ImportBlocked("无法识别中断的作者操作状态。")
        target = self.bound_target(account, record)
        work = self.work_path(record)
        if directory_id(work) != record["work_id"]:
            raise ImportBlocked(f"作者操作的工作目录已变化。{work}")
        archived, replacement = work / "original", work / "replacement"
        live_id, archived_id = directory_id(target), directory_id(archived)
        before, after = record["before_id"], record["after_id"]
        if live_id == before and archived_id is None:
            try:
                self.check_source(target, record)
            except (OSError, ValueError):
                self.complete(account, record, "aborted")
                raise
            if not self.matches(replacement, after, record["after_tree"]):
                self.complete(account, record, "aborted")
                raise ImportBlocked("待提交涂装已变化，已保留原涂装。")
            self.bound_target(account, record)
            rename_new(target, archived)
            live_id, archived_id = None, before
        if archived_id != before:
            raise ImportBlocked(f"无法识别作者修改前的目录。{archived}")
        if live_id is None:
            self.bound_target(account, record)
            if (not self.matches(archived, before, record["before_tree"])
                    or not self.matches(replacement, after, record["after_tree"])):
                self.bound_target(account, record)
                if directory_id(archived) != before:
                    raise ImportBlocked(f"作者修改前的目录已经被替换。{archived}")
                rename_new(archived, target)
                return self.complete(account, record, "aborted")
            self.bound_target(account, record)
            rename_new(replacement, target)
        if not self.matches(target, after, record["after_tree"]):
            raise ImportBlocked(f"作者操作的目标已被占用或改写，已保留原目录。{archived}")
        return self.complete(account, record, "done")

    @staticmethod
    def matches(path: Path, identity: list[int], digest: str) -> bool:
        try:
            return directory_id(path) == identity and token_for(snapshot(path)[0]) == digest
        except (OSError, ValueError):
            return False

    def remove_work(self, account: SaveAccount, record: dict) -> None:
        if record.get("work_id") is None:
            return
        work = self.work_path(record)
        identity = directory_id(work)
        if identity is not None:
            if identity != record["work_id"]:
                raise ImportBlocked(f"作者操作的工作目录已被替换。{work}")
            account.check_write()
            shutil.rmtree(work)

    def complete(self, account: SaveAccount, record: dict, status: str) -> dict:
        history = self.history(account)
        event = {**record, "phase": status, "completed_at": utc_now()}
        history["events"][event["id"]] = event
        if status == "done":
            head = event["id"] if event["action"] == "change" else event["previous"]
            if head:
                history["heads"][event["target"]] = {
                    "event": head, "directory_id": event["after_id"], "root_id": event["root_id"],
                    "asset_id": event["asset_id"],
                }
            else:
                history["heads"].pop(event["target"], None)
        write_report(account.account_state / "author-history.json", history, durable=True)
        self.remove_work(account, record)
        account.author_pending.unlink()
        return event
