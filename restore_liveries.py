from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

from dedupe_liveries import check_path, write_report
from import_liveries import ImportBlocked, SaveImporter, entry_id, rename_new, snapshot, utc_now
from livery_metadata import StagedAuthorEdits, author_digests, checked_header, verify_author_change, with_author
from livery_paths import validate_paths
from livery_vinyls import read_livery_payload, verify_livery_author, with_livery_author
from unpack_liveries import REQUIRED_FILES, UNIT_PATTERN


def token_for(*data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def directory_id(path: Path) -> list[int] | None:
    try:
        return entry_id(check_path(path, directory=True))
    except FileNotFoundError:
        return None


def changed_paths(before: dict, after: dict) -> list[dict]:
    return [
        {"path": path, "change": "modified" if path in before and path in after else
         "removed" if path in before else "added"}
        for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)
    ]


def current_folders(entries: dict, *, is_copy: bool) -> dict:
    prefix = ""
    if not is_copy:
        link = next((entry for path, entry in entries.items() if path.casefold() == "current"), {})
        if link.get("type") != "link" or not link.get("directory") or not link.get("relative_target"):
            raise ImportBlocked("存档快照中缺少有效的 current 目录链接。")
        root = (link["relative_target"] + "/ContainersRoot").casefold()
        root_path = next((path for path, entry in entries.items()
                          if path.casefold() == root and entry["type"] == "directory"), None)
        if root_path is None:
            raise ImportBlocked("存档快照中缺少 current 指向的 ContainersRoot。")
        prefix = root_path + "/"

    folders = {}
    for path, entry in entries.items():
        if path == "." or not path.startswith(prefix):
            continue
        folder, _, relative = path[len(prefix):].partition("/")
        if folder.casefold().startswith("user") or entries[prefix + folder]["type"] != "directory":
            continue
        contents = folders.setdefault(folder, {})
        if relative:
            contents[relative] = entry
    return folders


def windows_link_target(value: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(value).removeprefix("\\\\?\\")))


def restore_links(stage: Path, account: Path, entries: dict) -> None:
    for name, link in entries.items():
        if link["type"] != "link":
            continue
        relative = link["relative_target"]
        target_type = "directory" if link["directory"] else "file"
        if (relative not in entries or entries[relative]["type"] != target_type
                or (stage / name).parent.relative_to(stage).as_posix() not in entries
                or (stage / name).relative_to(stage).as_posix() != name or ".." in Path(name).parts):
            raise ImportBlocked(f"备份链接记录无效：{name}")
        path = stage / name
        target = account / relative
        if link["junction"]:
            if os.name != "nt" or any(char in str(path) + str(target) for char in '%"\r\n'):
                raise ImportBlocked(f"无法重建 Windows 联接点：{name}")
            try:
                subprocess.run(f'cmd.exe /d /v:off /c mklink /j "{path}" "{target}"',
                               check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            except subprocess.CalledProcessError as error:
                raise ImportBlocked(f"无法重建 Windows 联接点：{name}") from error
        else:
            if not Path(link["target"]).is_absolute():
                target = Path(os.path.relpath(stage / relative, path.parent))
            path.symlink_to(target, target_is_directory=link["directory"])
        actual = os.readlink(path)
        if windows_link_target(actual) != windows_link_target(target) or path.is_junction() != link["junction"]:
            raise ImportBlocked(f"备份链接回读校验失败：{name}")


class SaveRestorer:
    def __init__(self, importer: SaveImporter, authors: StagedAuthorEdits):
        self.importer = importer
        self.authors = authors
        self.pending = importer.restore_pending
        self.history = importer.account_state / "restore-history.json"

    def read_record(self, path: Path, default):
        try:
            check_path(path)
        except FileNotFoundError:
            return default
        return json.loads(path.read_bytes())

    def history_records(self) -> list[dict]:
        events = {}
        for path in (*self.importer.legacy_account_files("restore-history.json"), self.history):
            events.update((event["id"], event) for event in self.read_record(path, []))
        return sorted(events.values(), key=lambda event: (event["completed_at"], event["id"]))

    def apply_history(self, journal: dict) -> None:
        history = []
        cutoff = None
        for event in reversed(self.history_records()):
            if cutoff is not None and event["completed_at"] > cutoff:
                continue
            history.append(event)
            if event["action"] == "full":
                cutoff = event["backup_created_at"]

        for event in reversed(history):
            for entry in journal["entries"].values():
                if entry["status"] != "committed":
                    continue
                if event["action"] == "full":
                    if event["backup_created_at"] < entry["updated_at"] <= event["completed_at"]:
                        entry.update(status="reverted", restored_at=event["completed_at"], error=None)
                    elif entry["updated_at"] <= event["backup_created_at"]:
                        entry["restored_from_backup"] = True
                elif (event["batch_id"], event["candidate_id"], event["imported_at"]) == (
                    journal["batch_id"], entry["id"], entry["updated_at"],
                ):
                    if event["action"] == "remove":
                        entry["status"] = "reverted"
                    else:
                        entry.update(author_restored=True, sha256=event["after_sha256"], directory_id=event["after_id"])
                    entry.update(restored_at=event["completed_at"], error=None)

    def status(self) -> dict:
        history = self.history_records()
        return {"pending": self.importer.pending_restore_path() is not None, "last": history[-1] if history else None}

    def account_snapshots(self, journal: dict) -> tuple[Path, dict, dict, dict]:
        root = self.importer.active_save_root()
        manifest = self.importer.backup_manifest(journal)
        if manifest is None:
            raise ImportBlocked("没有可供本批恢复的全量备份。")
        backup = self.importer.verify_backup(manifest.parent)
        current, signatures = snapshot(self.importer.account, allow_links=True)
        if self.importer.active_save_root() != root:
            raise ImportBlocked("比较期间当前存档版本已切换，请重试。")
        return manifest, backup, current, signatures

    def full_plan(self, journal: dict) -> tuple[dict, dict, dict, dict]:
        self.importer.check_write()
        manifest, backup, current, signatures = self.account_snapshots(journal)
        changes = changed_paths(current, backup["entries"])
        preview = {
            "action": "full", "target": str(self.importer.account), "backup_created_at": backup["created_at"],
            "save_is_copy": self.importer.location.is_copy,
            "backup_manifest": str(manifest),
            "change_count": len(changes), "changes": changes,
            "token": token_for("full", current, signatures, backup),
        }
        return preview, backup, current, signatures

    def livery_plan(self, action: str, entry: dict, candidate: dict) -> tuple[dict, dict, dict, dict]:
        self.importer.check_idle()
        target = self.importer.save_root / candidate["target_name"]
        if entry["status"] != "committed" or entry["target_name"] != target.name:
            raise ImportBlocked("只能恢复本批仍在存档中的已导入涂装。")
        try:
            current, signatures = snapshot(target)
        except FileNotFoundError as error:
            raise ImportBlocked("存档中的这份涂装已不存在，请刷新核对。") from error
        expected = {name: {"type": "file", "sha256": value} for name, value in entry["sha256"].items()}
        files = {path: {key: value for key, value in info.items() if key != "size"}
                 for path, info in current.items() if path != "."}
        differences = changed_paths(expected, files)
        if list(signatures["."][:2]) != entry["directory_id"] and (not entry.get("restored_from_backup") or differences):
            raise ImportBlocked("同名目录已被替换，无法确认它属于这条导入记录。")
        previous, restored = {}, {}
        if action == "author":
            if not entry.get("author_edit") or entry.get("author_restored"):
                raise ImportBlocked("这份涂装没有可还原的导入作者修改。")
            if any(files.get(name, {}).get("type") != "file" for name in REQUIRED_FILES):
                raise ImportBlocked("当前涂装缺少完整的三件套，无法还原作者。")
            previous = self.authors.read_files(target)
            if author_digests(previous) != {name: files[name]["sha256"] for name in previous}:
                raise ImportBlocked("读取期间涂装发生变化，请刷新后重新预览。")
            original = {name: self.authors.backup(candidate, name) for name in previous}
            carid = int(candidate["carid"])
            original_header = checked_header(original["header"])
            live_header = checked_header(previous["header"])
            if live_header.asset_id != original_header.asset_id or live_header.carid != original_header.carid:
                raise ImportBlocked("当前涂装的资源标识或车型已变化，无法安全还原作者。")
            header_author = original_header.identity()
            original_body = read_livery_payload(original["C_livery"], carid).author_identity
            restored = {
                "header": with_author(previous["header"], header_author),
                "C_livery": with_livery_author(previous["C_livery"], carid, original_body),
            }
            verify_author_change(previous["header"], restored["header"], header_author)
            verify_livery_author(previous["C_livery"], restored["C_livery"], carid, original_body)
            for name in restored:
                if files[name]["sha256"] == entry["sha256"][name]:
                    restored[name] = original[name]
        preview = {
            "action": action, "candidate_id": candidate["id"], "target": str(target),
            "change_count": len(differences), "changes": differences,
            "operation_changes": (
                [{"path": name, "change": "removed"} for name in sorted(files)] if action == "remove"
                else [{"path": name, "change": "modified"} for name in sorted(restored)
                      if previous[name] != restored[name]]
            ),
            "token": token_for(action, entry["updated_at"], current, signatures, author_digests(restored) if restored else {}),
        }
        if restored:
            preview["before"] = {**live_header.identity(),
                                 "body_identity": read_livery_payload(previous["C_livery"], carid).author_identity}
            preview["after"] = {**header_author, "body_identity": original_body}
        return preview, current, signatures, restored

    def preview(self, action: str, journal: dict, entry: dict | None, candidate: dict | None) -> dict:
        self.importer.check_no_pending_restore()
        self.importer.check_no_pending_author()
        if action == "compare":
            _, backup, current, _ = self.account_snapshots(journal)
            is_copy = self.importer.location.is_copy
            changes = changed_paths(current_folders(backup["entries"], is_copy=is_copy),
                                    current_folders(current, is_copy=is_copy))
            return {"action": action, "target": str(self.importer.save_path), "changes": changes}
        if action == "full":
            return self.full_plan(journal)[0]
        if action not in {"remove", "author"} or entry is None or candidate is None:
            raise ImportBlocked("无效的存档恢复操作。")
        return self.livery_plan(action, entry, candidate)[0]

    def work_path(self, record: dict) -> Path:
        token = record["id"]
        if uuid.UUID(hex=token).hex != token:
            raise ImportBlocked("恢复记录的编号无效。")
        root = Path(record["backup_root"]) if record["in_backup"] else self.importer.account.parent
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise ImportBlocked(f"恢复记录的工作目录位置无效：{root}")
        if record["in_backup"]:
            validate_paths(backup=root, save=self.importer.account, state=self.importer.account_state)
        return root / f".fh6-restore-{token}"

    def target_path(self, record: dict) -> Path:
        action = record["action"]
        if action == "full":
            target = self.importer.account
        elif action in {"remove", "author"}:
            name = record["target_name"]
            match = UNIT_PATTERN.fullmatch(name)
            if not match or match[1] != name:
                raise ImportBlocked("恢复记录的涂装目录名无效。")
            save_root = Path(record["save_root"])
            self.importer.location.verify_binding(save_root)
            if self.importer.active_save_root() != save_root:
                raise ImportBlocked("当前存档版本已切换，无法继续单条恢复。")
            target = save_root / name
        else:
            raise ImportBlocked("无效的存档恢复操作。")
        if target != Path(record["target"]):
            raise ImportBlocked("恢复记录与当前账号的目标路径不匹配。")
        return target

    def archive_path(self, record: dict, work: Path, target: Path) -> Path:
        name = record.get("archive_name", "original")
        allowed = {"original"} if record["action"] == "full" else {"original", target.name}
        if name not in allowed:
            raise ImportBlocked("恢复记录的归档目录名无效。")
        return work / name

    def discard_preparation(self, work: Path) -> None:
        if (work.resolve(strict=True) != work or not work.name.startswith(".fh6-restore-")
                or any(path.name != "replacement" for path in work.iterdir())):
            raise ImportBlocked("保留了恢复的工作目录，请手动核对。")
        shutil.rmtree(work)

    def prepare_replacement(self, record: dict, target: Path, replacement: Path,
                            backup: dict | None, current: dict, restored: dict) -> None:
        if backup is not None:
            shutil.copytree(Path(record["backup_manifest"]).parent / "files", replacement)
            entries, _ = snapshot(replacement)
            if entries != {name: info for name, info in backup["entries"].items() if info["type"] != "link"}:
                raise ImportBlocked("准备恢复的存档与全量备份不一致。")
            restore_links(replacement, self.importer.account, backup["entries"])
        elif restored:
            shutil.copytree(target, replacement)
            for name, data in restored.items():
                (replacement / name).write_bytes(data)
            after, _ = snapshot(replacement)
            expected = {**current, **{name: {"type": "file", "size": len(data),
                                            "sha256": hashlib.sha256(data).hexdigest()}
                                     for name, data in restored.items()}}
            if after != expected:
                raise ImportBlocked("待还原的涂装有作者之外的文件变化。")
            record["after_sha256"] = {name: after[name]["sha256"] for name in REQUIRED_FILES}
        if backup is not None or restored:
            record["after_id"] = entry_id(check_path(replacement, directory=True))
            if not record["after_id"][1]:
                raise ImportBlocked("无法识别准备恢复的目录。")
            record["after_token"] = token_for(snapshot(replacement, literal_links=backup is not None)[0])

    def start(self, action: str, token: str, journal: dict, entry: dict | None, candidate: dict | None) -> dict:
        with self.importer.locked_account():
            self.importer.check_no_pending_restore()
            self.importer.check_no_pending_author()
            backup, restored = None, {}
            if action == "full":
                preview, backup, current, signatures = self.full_plan(journal)
                updates = {"backup_created_at": backup["created_at"], "backup_manifest": preview["backup_manifest"],
                           "batch_id": self.importer.batch.name}
            elif action in {"remove", "author"} and entry is not None and candidate is not None:
                preview, current, signatures, restored = self.livery_plan(action, entry, candidate)
                updates = {"batch_id": journal["batch_id"], "candidate_id": candidate["id"],
                           "target_name": candidate["target_name"], "archive_name": candidate["target_name"],
                           "save_root": str(self.importer.save_root),
                           "imported_at": entry["updated_at"]}
            else:
                raise ImportBlocked("无效的存档恢复操作。")
            if preview["token"] != token:
                raise ImportBlocked("存档或备份已变化，请重新预览后确认。")
            if action == "full" and not preview["change_count"]:
                raise ImportBlocked("存档已与所选全量备份一致。")
            volume = signatures["."][0]
            record = {"id": uuid.uuid4().hex, "action": action, "target": preview["target"],
                      "changes": preview["changes"] if action == "full" else preview["operation_changes"],
                      "batch_path": str(self.importer.batch),
                      "backup_root": str(self.importer.backup_root),
                      "in_backup": self.importer.backup_root.stat().st_dev == volume,
                      "before_id": list(signatures["."][:2]), "after_id": None,
                      "before_token": token_for(current, signatures), **updates}
            work = self.work_path(record)
            target = self.target_path(record)
            self.importer.check_write()
            if work.parent.stat().st_dev != volume or not record["before_id"][1]:
                raise ImportBlocked("无法在同一卷内保留恢复前的目录。")
            work.mkdir()
            try:
                self.prepare_replacement(record, target, work / "replacement", backup, current, restored)
                write_report(self.pending, record, durable=True)
            finally:
                if not self.pending.exists(follow_symlinks=False):
                    self.discard_preparation(work)
            return self.finish(record, self.pending)

    def resume(self) -> dict:
        with self.importer.locked_account():
            self.importer.check_no_pending_author()
            pending = self.importer.pending_restore_path()
            if pending is None:
                raise ImportBlocked("没有待继续的恢复操作。")
            record = self.read_record(pending, None)
            if pending != self.pending:
                record.setdefault("backup_root", str(pending.parent))
            return self.finish(record, pending)

    def cancel(self) -> None:
        with self.importer.locked_account():
            self.importer.check_no_pending_author()
            pending = self.importer.pending_restore_path()
            if pending is None:
                raise ImportBlocked("没有待撤回的恢复操作。")
            record = self.read_record(pending, None)
            if pending != self.pending:
                record.setdefault("backup_root", str(pending.parent))
            target = self.target_path(record)
            work = self.work_path(record)
            check_path(work, directory=True)
            archived = self.archive_path(record, work, target)
            live_id, archive_id = directory_id(target), directory_id(archived)
            before = record["before_id"]
            self.importer.check_write()
            if record["action"] != "full":
                self.target_path(record)
            if live_id is None and archive_id == before:
                rename_new(archived, target)
            elif live_id != before or archive_id is not None:
                raise ImportBlocked("目录已就位或被占用，请继续恢复或核对当前存档。")
            pending.unlink()
            self.discard_preparation(work)

    def finish(self, record: dict, pending: Path) -> dict:
        self.importer.check_write()
        target = self.target_path(record)
        work = self.work_path(record)
        check_path(work, directory=True)
        archived = self.archive_path(record, work, target)
        replacement = work / "replacement"
        live_id = directory_id(target)
        archive_id = directory_id(archived)
        before, after = record["before_id"], record["after_id"]
        if after is not None and live_id != after:
            self.importer.check_write()
            if (directory_id(replacement) != after
                    or token_for(snapshot(replacement, literal_links=record["action"] == "full")[0]) != record["after_token"]):
                raise ImportBlocked("待恢复的目录已变化，请撤回这次恢复并重新预览。")
        if live_id == before and archive_id is None:
            current, signatures = snapshot(target, allow_links=record["action"] == "full")
            if token_for(current, signatures) != record["before_token"]:
                pending.unlink()
                self.discard_preparation(work)
                raise ImportBlocked("存档在确认后发生变化，请重新预览。")
            self.importer.check_write()
            if record["action"] != "full":
                self.target_path(record)
            rename_new(target, archived)
            live_id, archive_id = None, before
        if archive_id != before:
            raise ImportBlocked("无法识别恢复前保留的目录，请核对恢复记录。")
        if after is not None and live_id is None:
            if directory_id(replacement) != after:
                raise ImportBlocked("待恢复的目录已变化，请核对恢复记录。")
            self.importer.check_write()
            if record["action"] != "full":
                self.target_path(record)
            rename_new(replacement, target)
            live_id = after
        if after is not None and live_id != after:
            raise ImportBlocked("恢复目标位置已被占用，已保留移出的目录。")
        history = self.read_record(self.history, [])
        event = next((event for event in history if event["id"] == record["id"]), None)
        if event is None:
            event = {**record, "completed_at": utc_now(), "archive": str(archived)}
            write_report(self.history, [*history, event], durable=True)
        pending.unlink()
        return event
