from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.request import urlopen

from dedupe_liveries import check_path
from livery_vinyls import MAX_LIVERY_BYTES, read_livery_payload, verify_livery_author, with_livery_author
from unpack_liveries import UNIT_PATTERN


MAX_HEADER = 1024 * 1024
AUTHOR_FILES = ("header", "C_livery")
CAR_NAMES_URL = "https://fastly.jsdelivr.net/gh/hx-zh/fh6-livery-viewer@main/cars.json"
MAX_CAR_TABLE_BYTES = 2 * 1024 * 1024
_car_names_lock = Lock()
_cached_car_names_url: str | None = None
_cached_car_names: dict[int, str] = {}
_next_car_names_refresh = 0.0


@dataclass
class HeaderMetadata:
    name: str
    author_offset: int
    author_identity: str
    author: str | None = None
    author_end: int = 0
    carid: int | None = None
    asset_id: str | None = None
    error: str = ""
    game_date: date | None = None
    description: str = ""
    kind: int | None = None
    declared_layers: int | None = None
    game_time: datetime | None = None

    def card_fields(self) -> dict:
        return {
            "name": self.name, "author": self.author, "header_author_identity": self.author_identity,
            "header_carid": self.carid, "metadata_error": self.error,
            "header_version": 7, "header_kind": self.kind, "asset_id": self.asset_id,
            "description": self.description, "header_layers": self.declared_layers,
            "game_date": self.game_date.isoformat() if self.game_date else None,
            "game_time": self.game_time.isoformat(" ", timespec="milliseconds") if self.game_time else None,
        }

    def identity(self) -> dict:
        return {"name": self.author, "identity": self.author_identity}


def parse_header(raw: bytes) -> HeaderMetadata:
    """Read the FH6 v7 layout documented by the local ForzaHeaderEditor."""
    def uint(offset: int) -> int:
        if offset + 4 > len(raw):
            raise ValueError("header 字段被截断")
        return struct.unpack_from("<I", raw, offset)[0]

    def text(offset: int) -> tuple[str, int]:
        length = uint(offset)
        end = offset + 4 + length * 2
        if length > 65536 or end > len(raw):
            raise ValueError("header 字符串长度无效")
        return raw[offset + 4:end].decode("utf-16le"), end

    if not 8 <= len(raw) <= MAX_HEADER or uint(0) != 7:
        raise ValueError("仅支持 FH6 版本 7 的 header")
    name, offset = text(4)
    description, offset = text(offset)
    author_offset = offset + 20
    if author_offset + 8 > len(raw):
        raise ValueError("header 作者身份字段被截断")
    info = HeaderMetadata(name, author_offset, raw[author_offset:author_offset + 8].hex().upper(),
                          description=description, kind=uint(offset + 16))
    year, month, _, day, hour, minute, second, ms = struct.unpack_from("<8H", raw, offset)
    try:
        info.game_date = date(year, month, day)
        info.game_time = datetime(year, month, day, hour, minute, second, ms * 1000)
    except ValueError:
        pass
    try:
        author, info.author_end = text(author_offset + 8)
    except ValueError as error:
        info.error = str(error)
        return info

    marker = info.author_end + 28
    has_car = info.kind in (3, 4, 5)
    trailer_tag = raw[marker:marker + 2]
    # Car liveries use the same ID offsets with these three observed trailer tags.
    supported = trailer_tag == b"\x01\x02" or (has_car and trailer_tag in (b"\x01\x00", b"\x00\x02"))
    if supported and len(raw) >= marker + (33 if has_car else 29):
        info.declared_layers = uint(marker + 9)
        asset_offset = marker + 13
        if has_car:
            info.carid = uint(asset_offset)
            asset_offset += 4
        info.asset_id = raw[asset_offset:asset_offset + 16].hex().upper()
    else:
        info.error = "header 尾部布局不匹配"
    if any(ord(character) < 32 for character in author):
        info.error = "作者显示名包含无效字符"
    else:
        info.author = author
    return info


def checked_header(raw: bytes) -> HeaderMetadata:
    header = parse_header(raw)
    if header.error:
        raise ValueError(header.error)
    return header


def read_header(path: Path) -> bytes:
    return read_bounded(path, MAX_HEADER)


def read_bounded(path: Path, limit: int) -> bytes:
    if check_path(path).st_size > limit:
        raise ValueError(f"{path.name} 文件过大")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} 文件过大")
    return data


def verify_author_change(original: bytes, updated: bytes, author: dict) -> tuple[HeaderMetadata, HeaderMetadata]:
    before, after = checked_header(original), checked_header(updated)
    if after.identity() != author or before.asset_id != after.asset_id:
        raise ValueError("写入后的作者或资源标识校验失败。")
    if (original[:before.author_offset] != updated[:after.author_offset]
            or original[before.author_end:] != updated[after.author_end:]):
        raise ValueError("写入后发现作者字段以外的字节发生变化。")
    return before, after


def with_author(original: bytes, author: dict) -> bytes:
    if (not isinstance(author, dict) or not isinstance(author.get("name"), str)
            or not isinstance(identity := author.get("identity"), str) or len(identity) != 16):
        raise ValueError("作者身份格式无效。")
    before = checked_header(original)
    if before.kind in (4, 5):
        raise ValueError("基础和拍卖涂装仅支持读取。")
    encoded = author["name"].encode("utf-16le")
    updated = (
        original[:before.author_offset] + bytes.fromhex(identity)
        + struct.pack("<I", len(encoded) // 2) + encoded + original[before.author_end:]
    )
    verify_author_change(original, updated, author)
    return updated


def author_key(name: str | None) -> str | None:
    if name and any(not char.isspace() and unicodedata.category(char) != "Cf" for char in name):
        return name.strip().casefold()
    return None


def author_diagnostics(name: str | None, header: str | None, body: str | None) -> dict:
    """Offline structure only. A matching prefix says nothing about account ownership."""
    def status(value):
        if value is None:
            return "unreadable"
        if value == "0" * 16:
            return "missing"
        return "matched" if re.fullmatch(r"[0-9A-Fa-f]{12}0900", value) else "unexpected"

    return {"name_missing": name is not None and author_key(name) is None,
            "header": status(header), "body": status(body),
            "same": header == body if header is not None and body is not None else None}


def author_change(before: dict, selection: dict, authors: list[dict]) -> dict:
    """Resolve an explicit edit against the current pair. Legacy requests select both."""
    if not isinstance(selection, dict):
        raise ValueError("请选择要修改的作者字段。")
    scope = selection.get("scope", "both")
    manual = "manual_identity" in selection
    if scope == "name" or (manual and scope == "both"):
        name = selection.get("name")
        if (not isinstance(name, str) or (name != "" and not author_key(name))
                or any(unicodedata.category(c) in ("Cc", "Cs") for c in name)
                or len(name.encode("utf-16le")) > 65536 * 2):
            raise ValueError("请填写有效的作者显示名。")
        if set(selection) == {"scope", "name"} and scope == "name":
            return {**before, "name": name}
    if manual:
        keys = {"scope", "manual_identity"}
        if scope == "both":
            keys.add("name")
        if scope not in ("both", "identity") or set(selection) != keys:
            raise ValueError("作者修改范围无效。")
        identity = selection["manual_identity"]
        if not isinstance(identity, str) or not re.fullmatch(r"[0-9A-Fa-f]{16}", identity):
            raise ValueError("身份字段须为 16 位十六进制值。")
        return {"name": selection.get("name", before["name"]),
                "identity": identity.upper(), "body_identity": identity.upper()}
    if scope not in ("both", "identity") or set(selection) - {"name", "identity", "scope"}:
        raise ValueError("作者修改范围无效。")
    pair = {key: selection.get(key) for key in ("name", "identity")}
    if not any(all(item[k] == v for k, v in pair.items()) for item in authors):
        raise ValueError("所选作者身份已无法从当前存档核实，请重新选择。")
    return {"name": pair["name"] if scope == "both" else before["name"],
            "identity": pair["identity"], "body_identity": pair["identity"]}


def save_authors(save_root: Path) -> tuple[list[dict], list[dict[str, str]]]:
    check_path(save_root, directory=True)
    authors = Counter()
    failures = []

    def record_failure(path: Path | str, operation: str, error: Exception) -> None:
        detail = error.strerror if isinstance(error, OSError) else None
        failures.append({"path": str(path), "reason": f"{operation}：{detail or error}"})

    def record_walk_error(error: OSError) -> None:
        record_failure(error.filename or save_root, "无法枚举目录", error)

    for directory, folders, files in save_root.walk(on_error=record_walk_error):
        if directory == save_root:
            folders[:] = [name for name in folders if UNIT_PATTERN.fullmatch(name)]
            for name in folders[:]:
                child = directory / name
                try:
                    check_path(child, directory=True)
                except (OSError, ValueError) as error:
                    folders.remove(name)
                    record_failure(child, "无法检查子目录", error)
            continue
        folders.clear()
        if "header" not in files:
            continue
        path = directory / "header"
        try:
            raw = read_header(path)
        except (OSError, ValueError) as error:
            record_failure(path, "无法读取 header", error)
            continue
        try:
            header = checked_header(raw)
        except ValueError as error:
            record_failure(path, "无法解析 header", error)
            continue
        if author_key(header.author):
            authors[header.author, header.author_identity] += 1
    failures.sort(key=lambda failure: failure["path"].casefold())
    return [
        {"name": name, "identity": identity, "source_count": authors[name, identity]}
        for name, identity in sorted(authors, key=lambda pair: (pair[0].casefold(), pair[0], pair[1]))
    ], failures


def parse_car_names(raw: bytes) -> dict[int, str]:
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(table := data.get("fh6", data), dict):
        raise ValueError("车型表格式无效。")
    names = {}
    for carid, name in table.items():
        if 1 <= len(carid) <= 10 and carid.isascii() and carid.isdigit() and isinstance(name, str) and name.strip():
            names[int(carid)] = name.strip()
    if not names:
        raise ValueError("车型表中没有可读取的 FH6 车型。")
    return names


def online_car_names(url: str) -> dict[int, str]:
    global _cached_car_names_url, _cached_car_names, _next_car_names_refresh
    with _car_names_lock:
        if url != _cached_car_names_url:
            _cached_car_names_url = url
            _cached_car_names = {}
            _next_car_names_refresh = 0
        if monotonic() >= _next_car_names_refresh:
            try:
                with urlopen(url, timeout=3) as response:
                    raw = response.read(MAX_CAR_TABLE_BYTES + 1)
                if len(raw) > MAX_CAR_TABLE_BYTES:
                    raise ValueError("在线车型表过大。")
                _cached_car_names = parse_car_names(raw)
            except (OSError, HTTPException, ValueError, RecursionError):
                _next_car_names_refresh = monotonic() + 60
            else:
                _next_car_names_refresh = monotonic() + 3600
        return _cached_car_names.copy()


def read_car_names(path: Path | None = None, cdn_url: str | None = None) -> dict[int, str]:
    if path is not None:
        local = os.environ.get("LOCALAPPDATA")
        # Older settings can explicitly point into the Viewer's private cache.
        if not local or not path.resolve().is_relative_to((Path(local) / "FH6LiveryViewer").resolve()):
            return parse_car_names(path.read_bytes())
    return online_car_names(cdn_url or CAR_NAMES_URL)


def replace_bytes(
    path: Path, data: bytes, *, expected: bytes | None = None, temporary_dir: Path | None = None,
) -> None:
    temporary = tempfile.NamedTemporaryFile(dir=temporary_dir or path.parent, prefix=".author-", suffix=".tmp", delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if temporary_path.read_bytes() != data:
            raise ValueError("临时文件校验失败。")
        if expected is not None and read_bounded(path, len(expected)) != expected:
            raise ValueError(f"暂存 {path.name} 已变化，请刷新后重新确认。")
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def author_digests(files: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(files[name]).hexdigest() for name in AUTHOR_FILES}


class StagedAuthorEdits:
    """Recover confirmed writes to the two staged files under the batch lock."""

    def __init__(self, batch: Path):
        self.batch = batch
        self.root = batch / "author-edits"
        self.pending = self.root / "pending.json"

    def staged_directory(self, entry: dict) -> Path:
        directory = self.batch / entry["staged_path"]
        check_path(self.batch / "candidates", directory=True)
        check_path(directory.parent, directory=True)
        check_path(directory, directory=True)
        return directory

    def backup(self, entry: dict, name: str) -> bytes:
        folder = self.root / entry["id"]
        check_path(self.root, directory=True)
        check_path(folder, directory=True)
        raw = read_bounded(folder / f"{name}.original", MAX_HEADER if name == "header" else MAX_LIVERY_BYTES)
        if hashlib.sha256(raw).hexdigest() != entry["sha256"][name]:
            raise ValueError(f"原始 {name} 备份与解包清单不匹配。")
        return raw

    def pair_record(self, entry: dict, digests: dict) -> Path:
        return self.root / entry["id"] / f"pair-{digests['header']}-{digests['C_livery']}.json"

    def read_edit(self, entry: dict, digests: dict) -> dict:
        original = {name: self.backup(entry, name) for name in AUTHOR_FILES}
        path = self.pair_record(entry, digests)
        check_path(path)
        record = json.loads(path.read_bytes())
        if not isinstance(record, dict) or not isinstance(record.get("edited_at"), str):
            raise ValueError("作者修改记录格式无效。")
        staged = self.read_files(self.staged_directory(entry))
        if (author_digests(staged) != {name: digests[name] for name in AUTHOR_FILES}
                or self.edit_record(entry, original, staged, record["edited_at"]) != record):
            raise ValueError("作者修改记录与暂存文件不匹配。")
        return {
            "before": record["before"], "after": record["after"], "asset_id": record["asset_id"],
            "edited_at": record["edited_at"], "backup": f"author-edits/{entry['id']}/header.original",
            "original_sha256": entry["sha256"]["header"], "header_sha256": digests["header"],
            "body_backup": f"author-edits/{entry['id']}/C_livery.original",
            "original_body_sha256": entry["sha256"]["C_livery"], "body_sha256": digests["C_livery"],
        }

    def read_files(self, folder: Path, suffix: str = "") -> dict[str, bytes]:
        return {
            "header": read_bounded(folder / f"header{suffix}", MAX_HEADER),
            "C_livery": read_bounded(folder / f"C_livery{suffix}", MAX_LIVERY_BYTES),
        }

    def write_record(self, path: Path, record: dict) -> None:
        replace_bytes(path, json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))

    def edit_record(self, entry: dict, original: dict, updated: dict, edited_at: str) -> dict:
        author = checked_header(updated["header"]).identity()
        before, after = verify_author_change(original["header"], updated["header"], author)
        carid = int(entry["carid"])
        body = read_livery_payload(updated["C_livery"], carid).author_identity
        previous_body = verify_livery_author(original["C_livery"], updated["C_livery"], carid, body)
        if body != after.author_identity and (before.author_identity != after.author_identity
                                              or original["C_livery"] != updated["C_livery"]):
            raise ValueError("修改身份时必须同步两个作者身份字段。")
        return {
            "before": {**before.identity(), "body_identity": previous_body},
            "after": {**after.identity(), "body_identity": body},
            "sha256": author_digests(updated), "asset_id": after.asset_id, "edited_at": edited_at,
        }

    def change(self, entry: dict, expected: dict, author: dict | None) -> None:
        current = self.read_files(self.staged_directory(entry))
        current_digests = author_digests(current)
        if current_digests != expected:
            raise ValueError("暂存作者文件已变化，请刷新后重新确认。")
        original = {
            name: current[name] if current_digests[name] == entry["sha256"][name] else self.backup(entry, name)
            for name in AUTHOR_FILES
        }
        updated = original
        if author is not None:
            header = {key: author[key] for key in ("name", "identity")}
            updated = {
                "header": with_author(current["header"], header),
                "C_livery": with_livery_author(current["C_livery"], int(entry["carid"]),
                                               author.get("body_identity", author["identity"])),
            }
            # Reuse the original compressed bytes when undoing an earlier identity edit.
            if (current["C_livery"] != updated["C_livery"]
                    and read_livery_payload(updated["C_livery"], int(entry["carid"])).data
                    == read_livery_payload(original["C_livery"], int(entry["carid"])).data):
                updated["C_livery"] = original["C_livery"]
        if updated == current:
            return
        folder = self.root / entry["id"]
        self.root.mkdir(exist_ok=True)
        check_path(self.root, directory=True)
        folder.mkdir(exist_ok=True)
        check_path(folder, directory=True)
        for name in AUTHOR_FILES:
            backup = folder / f"{name}.original"
            if not backup.exists(follow_symlinks=False):
                replace_bytes(backup, original[name])
            if self.backup(entry, name) != original[name]:
                raise ValueError(f"原始 {name} 备份校验失败。")
            replace_bytes(folder / f"{name}.next", updated[name])
        self.write_record(self.pending, {
            "id": entry["id"], "previous": current_digests, "target": author_digests(updated),
            "edited_at": datetime.now(timezone.utc).isoformat(),
        })
        self.recover({entry["id"]: entry})

    def recover(self, candidates: dict) -> bool:
        if not self.root.exists(follow_symlinks=False):
            return False
        check_path(self.root, directory=True)
        if not self.pending.exists(follow_symlinks=False):
            return False
        check_path(self.pending)
        pending = json.loads(self.pending.read_bytes())
        if (not isinstance(pending, dict) or not isinstance(candidate_id := pending.get("id"), str)
                or candidate_id not in candidates or not isinstance(previous := pending.get("previous"), dict)
                or not isinstance(pending.get("edited_at"), str)):
            raise ValueError("待恢复的作者修改记录无效。")
        entry = candidates[candidate_id]
        directory = self.staged_directory(entry)
        folder = self.root / entry["id"]
        original = {name: self.backup(entry, name) for name in AUTHOR_FILES}
        updated = self.read_files(folder, ".next")
        target = author_digests(updated)
        if target != pending.get("target"):
            raise ValueError("待恢复的作者文件与确认记录不匹配。")
        current = self.read_files(directory)
        for name, digest in author_digests(current).items():
            if digest not in (previous.get(name), target[name]):
                raise ValueError(f"暂存 {name} 已变化，无法继续写入作者身份。")

        edit = self.edit_record(entry, original, updated, pending["edited_at"]) if updated != original else None
        for name in AUTHOR_FILES:
            if current[name] != updated[name]:
                replace_bytes(directory / name, updated[name], expected=current[name], temporary_dir=folder)
        if self.read_files(directory) != updated:
            raise ValueError("写入后的暂存文件与确认内容不一致。")
        if edit is not None:
            self.write_record(self.pair_record(entry, target), edit)
        self.pending.unlink()
        for name in AUTHOR_FILES:
            (folder / f"{name}.next").unlink(missing_ok=True)
        return True
