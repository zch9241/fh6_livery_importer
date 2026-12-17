"""Read-only preview tool. Only accepts local FH6 files, never opens an author or import session."""
from __future__ import annotations

import hashlib
import re
import struct
import threading
import zipfile
import zlib
from pathlib import Path
from xml.etree.ElementTree import ParseError

from livery_metadata import parse_header, read_bounded, read_header
from livery_paths import check_path, describe_save, detect_saves
from livery_positions import SAVE_LIVERY, layout_snapshot, read_game_layout
from livery_vinyls import MAX_LIVERY_BYTES, decode_livery_payload, read_livery_payload
from .assets import media_directory
from .scene import render_packet


ASSETS = {
    "preview.html": ("preview.html", "text/html; charset=utf-8"),
    "preview.css": ("preview.css", "text/css; charset=utf-8"),
    "preview.js": ("preview.js", "text/javascript; charset=utf-8"),
    "livery-renderer.js": ("livery-renderer.js", "text/javascript; charset=utf-8"),
}


def local_path(value):
    if (not isinstance(value, str) or not value.strip() or not Path(value).is_absolute()
            or value.startswith(("\\\\", "//")) or ".." in Path(value).parts
            or any(":" in part for part in Path(value).parts[1:])):
        raise ValueError("请选择本机文件或目录，或输入完整路径。")
    return Path(value)


def save_location(data):
    if type(data.get("copy")) is not bool:
        raise ValueError("请指定是否为存档副本。")
    return describe_save(local_path(data["save"]), copy=data["copy"])


def files(root, key):
    match = SAVE_LIVERY.fullmatch(key)
    if not match or match[2]:
        raise ValueError("涂装目录名无效。")
    folder = root / key
    if folder.is_dir():
        check_path(folder, directory=True)
        return folder / "C_livery", folder / "header", int(match[1])
    return root / (key + ".C_livery"), root / (key + ".header"), int(match[1])


def label(path):
    try:
        header = parse_header(read_header(path))
        return header.name, header.author or ""
    except (OSError, ValueError):
        return "", ""


def catalogue(data):
    location = save_location(data)
    root, revision = layout_snapshot(location)
    entries = []
    for key in read_game_layout(root)[1]:
        try:
            body, header, carid = files(root, key)
            check_path(body)
        except (ValueError, OSError):
            continue
        title, author = label(header)
        entries.append(dict(key=key, title=title or key, author=author, carid=carid))
    if layout_snapshot(location) != (root, revision):
        raise ValueError("存档已变化，请重新读取。")
    return dict(entries=entries, revision=revision)


def read_source(data):
    if "file" in data:
        path = local_path(data["file"])
        check_path(path.parent, directory=True)
        if path.name == "C_livery":
            folder = path.parent.name
            header = path.with_name("header")
        elif path.name.endswith(".C_livery"):
            folder = path.stem
            header = path.with_suffix(".header")
        else:
            raise ValueError("请选择 C_livery 或以 .C_livery 结尾的文件。")
        match = SAVE_LIVERY.fullmatch(folder)
        expected = int(match[1]) if match else None
        raw = read_bounded(path, MAX_LIVERY_BYTES)
        title = label(header)[0] or folder
    else:
        location = save_location(data)
        root = location.active_root()
        path, header, expected = files(root, data["key"])
        raw = read_bounded(path, MAX_LIVERY_BYTES)
        title = label(header)[0] or data["key"]
        if layout_snapshot(location) != (root, data["revision"]):
            raise ValueError("存档已变化，请重新读取涂装列表。")
    if "body_sha256" in data and hashlib.sha256(raw).hexdigest() != data["body_sha256"]:
        raise ValueError("涂装内容已变化，请刷新列表后重试。")
    payload = decode_livery_payload(raw) if expected is None else read_livery_payload(raw, expected)
    return payload, title


def sources(settings):
    saves, _ = detect_saves(settings.save_path, last_is_copy=settings.save_is_copy)
    try:
        game = str(media_directory(None).parent)
    except (OSError, ValueError):
        game = ""
    return dict(game=game, saves=[dict(path=str(item.location.path), copy=item.location.is_copy) for item in saves])


class PreviewTool:
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def cancel(self, request_id):
        with self.lock:
            if event := self.pending.get(request_id):
                event.set()

    def respond(self, handler, route, data):
        if route == "api/preview-3d/list":
            result = catalogue(data)
        elif route == "api/preview-3d/game":
            result = {"game": str(media_directory(local_path(data["game"])).parent)}
        elif route == "api/preview-3d/cancel":
            self.cancel(data["id"])
            result = {}
        elif route == "api/preview-3d/load":
            payload = self.load(data)
            try:
                handler.respond(200, "application/octet-stream", payload)
            except ConnectionError:
                pass  # The preview was closed during transfer.
            return
        else:
            handler.send_error(404)
            return
        handler.json_response(200, result)

    def load(self, data):
        uid = data["id"]
        if not isinstance(uid, str) or not re.fullmatch("[a-f0-9-]{36}", uid):
            raise ValueError("预览请求编号无效。")
        lod, chosen = data.get("lod", 0), data.get("parts", {})
        if type(lod) is not int or lod not in (0, 1, 2):
            raise ValueError("请选择有效的模型精度。")
        if not isinstance(chosen, dict) or len(chosen) > 64 or any(
                not isinstance(k, str) or not k.isdecimal() or type(v) is not int for k, v in chosen.items()):
            raise ValueError("部件选项无效。")
        event = threading.Event()

        def check():
            if event.is_set():
                raise ValueError("已取消加载。")

        with self.lock:
            if uid in self.pending or len(self.pending) >= 2:
                raise ValueError("其他模型正在加载，请稍后重试。")
            self.pending[uid] = event
        try:
            media = media_directory(local_path(data["game"]) if data.get("game") else None)
            check()
            payload, title = read_source(data)
            check()
            try:
                return render_packet(media, payload, lod, chosen, check, title)
            except (struct.error, IndexError, KeyError, OverflowError, ParseError, zipfile.BadZipFile,
                    zlib.error, NotImplementedError, RuntimeError) as error:
                raise ValueError(f"游戏资源损坏或版本不受支持，请核对安装目录。\n{error}") from error
        finally:
            with self.lock:
                self.pending.pop(uid, None)
