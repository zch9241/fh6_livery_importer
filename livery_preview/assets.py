"""Bounded, read-only access to the local FH6 installation. No files are extracted."""
from __future__ import annotations

import os
import re
import struct
import sys
import zipfile
from functools import lru_cache
from pathlib import Path

from PIL import Image

MIB = 1024 * 1024


def installation_roots():
    if sys.platform != "win32":
        return
    import winreg
    roots = [Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            roots.insert(0, Path(winreg.QueryValueEx(key, "SteamPath")[0]))
    except OSError:
        pass
    for steam in dict.fromkeys(roots):
        yield steam / "steamapps/common/ForzaHorizon6"
        try:
            with (steam / "steamapps/libraryfolders.vdf").open(encoding="utf-8", errors="replace") as f:
                for value in re.findall(r'"path"\s+"([^"]+)"', f.read(MIB)):
                    library = Path(value.replace("\\\\", "\\"))
                    if library.is_absolute():
                        yield library / "steamapps/common/ForzaHorizon6"
        except OSError:
            continue
    yield Path(os.environ.get("SystemDrive", "C:") + r"\XboxGames\Forza Horizon 6\Content")


def media_directory(root: Path | None) -> Path:
    for folder in [root] if root else installation_roots():
        media = folder if folder.name.lower() == "media" else folder / "media"
        if (media / "Cars").is_dir() and ((media / "Livery/Vinyls.zip").is_file()
                                         or (media / "Livery/Vinyls").is_dir()):
            return media.resolve(strict=True)
    raise ValueError("找不到车辆或纹饰资源。请在「游戏目录」中选择包含 media 的 FH6 安装目录。")


class Package:
    """A game package, either a zip or a directory. Treat embedded paths as untrusted."""

    def __init__(self, path: Path):
        self.path = path
        self.archive = None
        self.remaining = 256 * MIB

    def __enter__(self):
        if self.path.is_file():
            self.archive = zipfile.ZipFile(self.path)
            self.names = {entry.filename.replace("\\", "/").lower(): entry for entry in self.archive.infolist()}
        else:
            self.root = self.path.resolve(strict=True)
        return self

    def __exit__(self, *args):
        if self.archive:
            self.archive.close()

    def read(self, name: str, limit: int = 32 * MIB) -> bytes:
        name = name.replace("\\", "/")
        if ":" in name or any(part in ("", ".", "..") for part in name.split("/")):
            raise ValueError("游戏资源路径无效。")
        limit = min(limit, self.remaining)
        if self.archive:
            entry = self.names.get(name.lower())
            if entry is None:
                raise FileNotFoundError(name)
            if entry.file_size > limit:
                raise ValueError("游戏资源过大。")
            stream = self.archive.open(entry)
        else:
            path = (self.root / name).resolve(strict=True)
            if not path.is_relative_to(self.root):
                raise ValueError("游戏资源路径超出目录。")
            stream = path.open("rb")
        with stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("游戏资源过大。")
        self.remaining -= len(data)
        return data


def package_path(stem: Path) -> Path:
    archive = stem.with_name(stem.name + ".zip")
    return archive if archive.is_file() else stem


def car_description(package: Package) -> bytes:
    return package.read(package.path.stem + ".carbin", 4 * MIB)


def ordinal(data: bytes) -> int:
    if len(data) < 27 or data[:2] != b"\x07\x00":
        raise ValueError("不支持此车型的资源版本。")
    return struct.unpack_from("<I", data, 19)[0]


@lru_cache(maxsize=2)
def _index_slot(cars: Path, modified: int) -> dict[int, Path]:
    return {}


def find_car(media: Path, carid: int, cancel) -> Path:
    cars = media / "Cars"
    result = _index_slot(cars, cars.stat().st_mtime_ns)
    if carid in result:
        return result[carid]
    indexed = set(result.copy().values())
    for path in sorted(cars.iterdir()):
        cancel()
        if path in indexed:
            continue
        if path.suffix.lower() != ".zip" and not (path / (path.name + ".carbin")).is_file():
            continue
        try:
            with Package(path) as package:
                key = ordinal(car_description(package))
                result[key] = path
                if key == carid:
                    return path
        except (OSError, ValueError, zipfile.BadZipFile):
            continue
    raise ValueError(f"找不到车辆 ID {carid} 的模型。请检查游戏版本和安装目录。")


class Reader:
    def __init__(self, data, offset=0):
        self.data = data
        self.pos = offset

    def take(self, size):
        start = self.pos
        self.pos += size
        if size < 0 or self.pos > len(self.data):
            raise ValueError("资源数据被截断。")
        return self.data[start:self.pos]

    def get(self, fmt):
        return struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))

    def number(self, fmt="I"):
        return self.get(fmt)[0]

    def string(self, fmt="I"):
        return bytes(self.take(self.number(fmt))).decode("latin1").lower().replace("\\", "/")

    def count(self, fmt="I", limit=4096):
        count = self.number(fmt)
        if count > limit:
            raise ValueError("资源记录数超出范围。")
        return range(count)


def bundle(data):
    """Yield (tag, version, metadata, payload) views from a ForzaTech Grub bundle."""
    reader = Reader(memoryview(data))
    if reader.take(6) != b"burG\x01\x01":
        raise ValueError("不支持此游戏资源格式。")
    reader.take(10)
    for _ in reader.count("I", 32768):
        tag, major, minor, count, meta, offset, size, raw = reader.get("4sBBH4I")
        if size != raw or offset + size > len(data) or count > 256:
            raise ValueError("游戏资源区段无效。")
        attrs = {}
        headers = Reader(reader.data, meta)
        for _ in range(count):
            start = headers.pos
            key, flags, relative = headers.get("4sHH")
            part = Reader(reader.data, start + relative).take(flags >> 4)
            attrs[key[::-1]] = bytes(part)
        yield tag[::-1], (major, minor), attrs, reader.data[offset:offset + size]


def swatch(data: bytes, *, mask=False) -> Image.Image:
    for tag, _, attrs, pixels in bundle(data):
        if tag == b"TXCB" and b"TXCH" in attrs:
            header = attrs[b"TXCH"]
            width, height = struct.unpack_from("<II", header, 24)
            fmt, = struct.unpack_from("<I", header, 64)
            if not (0 < width <= 4096 and 0 < height <= 4096):
                break
            if mask and fmt == 3:
                return Image.frombytes("L", (width, height), pixels, "bcn", 4)
            if not mask and fmt == 9:
                return Image.frombytes("RGBA", (width, height), pixels, "bcn", (7, "BC7"))
    raise ValueError("不支持此贴图的尺寸或压缩格式。")
