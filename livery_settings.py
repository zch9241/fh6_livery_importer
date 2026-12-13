from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from threading import TIMEOUT_MAX
from urllib.parse import urlsplit

from dedupe_liveries import check_path, locked_manifest, write_report
from livery_metadata import read_car_names
from livery_navigation import KEY_GAP_MS, KEY_HOLD_MS
from livery_paths import (
    DEFAULT_BACKUP_ROOT, DEFAULT_STAGING_ROOT, SaveLocation, app_data_root, describe_save, detect_saves, validate_paths,
)
from unpack_liveries import DEFAULT_UNPACK_LIMITS, MIB, UnpackLimits


SETTINGS_SCHEMA = 1
DEFAULT_SIMILARITY_THRESHOLD = 80


@dataclass(frozen=True)
class Settings:
    save_path: Path | None = None
    save_is_copy: bool = False
    download_root: Path | None = None
    staging_root: Path = DEFAULT_STAGING_ROOT
    backup_root: Path = DEFAULT_BACKUP_ROOT
    cars_json: Path | None = None
    similarity_threshold: int = DEFAULT_SIMILARITY_THRESHOLD
    simulated_navigation: bool = False
    key_hold_ms: int = KEY_HOLD_MS
    key_gap_ms: int = KEY_GAP_MS
    unpack_max_mib: int = DEFAULT_UNPACK_LIMITS.max_bytes // MIB
    unpack_max_files: int = DEFAULT_UNPACK_LIMITS.max_files
    unpack_max_depth: int = DEFAULT_UNPACK_LIMITS.max_depth
    unpack_timeout_seconds: int = DEFAULT_UNPACK_LIMITS.timeout_seconds
    theme_mode: str = "system"
    theme_source: str = "windows"
    theme_color: str = "#4e509e"
    cars_cdn_url: str | None = None
    dynamic_compensation: bool = True

    @property
    def unpack_limits(self) -> UnpackLimits:
        return UnpackLimits(self.unpack_max_mib * MIB, self.unpack_max_files,
                            self.unpack_max_depth, self.unpack_timeout_seconds)

    def validate_locations(self) -> None:
        save = None
        if self.save_path is not None:
            save = describe_save(self.save_path, copy=self.save_is_copy)
            save.active_root()
        if self.download_root is not None and not self.download_root.is_dir():
            raise ValueError(f"下载目录不存在：{self.download_root}")
        for path in (self.staging_root, self.backup_root):
            if path.exists() and not path.is_dir():
                raise ValueError(f"输出路径必须是目录：{path}")
        validate_paths(download=self.download_root, staging=self.staging_root, backup=self.backup_root,
                       save=save.account if save else None)
        if self.cars_json is not None:
            read_car_names(self.cars_json, self.cars_cdn_url)


PATH_FIELDS = {"save_path", "download_root", "staging_root", "backup_root", "cars_json"}


def windows_accent() -> str | None:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as key:
            color, kind = winreg.QueryValueEx(key, "AccentColorMenu")
        if kind == winreg.REG_DWORD:
            # Explorer stores the red, green and blue channels in the low three bytes.
            return "#" + color.to_bytes(4, "little")[:3].hex()
    except (ImportError, OSError):
        pass
    return None


def appearance(settings: Settings) -> dict:
    color = windows_accent() if settings.theme_source == "windows" else settings.theme_color
    return {"mode": settings.theme_mode, "color": color}


def parse_settings(data: dict) -> Settings:
    defaults = asdict(Settings())
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int:
        raise ValueError("设置缺少有效的版本。")
    if data["schema_version"] != SETTINGS_SCHEMA:
        raise ValueError("设置版本不受支持。")
    url = data.get("cars_cdn_url")
    if url is not None:
        if not isinstance(url, str):
            raise ValueError("车型表 CDN 地址必须是网址。")
        url = url.strip()
        if url:
            try:
                parts = urlsplit(url)
                valid = parts.scheme in {"http", "https"} and parts.hostname and parts.port != 0
            except ValueError:
                valid = False
            if not valid or any(c.isspace() or ord(c) < 32 for c in url):
                raise ValueError("请输入完整的 HTTP 或 HTTPS 车型表地址。")
            defaults["cars_cdn_url"] = url
    for name in PATH_FIELDS:
        if name not in data:
            continue
        value = data[name]
        if value is None and defaults[name] is None:
            continue
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError(f"设置中的路径无效：{name}")
        defaults[name] = Path(value)
    if type(data.get("save_is_copy", False)) is not bool:
        raise ValueError("设置中的存档副本标记无效。")
    defaults["save_is_copy"] = data.get("save_is_copy", False)
    if type(data.get("simulated_navigation", False)) is not bool:
        raise ValueError("设置中的模拟按键开关无效。")
    defaults["simulated_navigation"] = data.get("simulated_navigation", False)
    compensation = data.get("dynamic_compensation", defaults["dynamic_compensation"])
    if type(compensation) is not bool:
        raise ValueError("设置中的动态补偿开关无效。")
    defaults["dynamic_compensation"] = compensation
    for name, choices in (("theme_mode", ("system", "light", "dark")), ("theme_source", ("windows", "custom"))):
        value = data.get(name, defaults[name])
        if value not in choices:
            raise ValueError(f"外观设置无效：{name}")
        defaults[name] = value
    color = data.get("theme_color", defaults["theme_color"])
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("自定义主题色必须是六位十六进制颜色。")
    defaults["theme_color"] = color.lower()
    max_ms = int(TIMEOUT_MAX * 1000)
    for name, minimum, maximum in (
        ("similarity_threshold", 0, 100), ("key_hold_ms", 1, max_ms), ("key_gap_ms", 0, max_ms),
        ("unpack_max_mib", 1, 2 ** 20), ("unpack_max_files", 1, 1_000_000),
        ("unpack_max_depth", 1, 16), ("unpack_timeout_seconds", 1, 3600),
    ):
        value = data.get(name, defaults[name])
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"设置中的数值超出范围：{name}（{minimum}–{maximum}）")
        defaults[name] = value
    return Settings(**defaults)


def select_save(settings: Settings, path: Path | None, *, copy: bool = False) -> SaveLocation:
    if path is not None:
        return describe_save(path, copy=copy)
    candidates, checked = detect_saves(settings.save_path, last_is_copy=settings.save_is_copy)
    if len(candidates) == 1:
        return candidates[0].location
    if candidates:
        choices = "\n".join(
            f"  {candidate.location.path}（{candidate.location.account.name}，"
            f"{datetime.fromtimestamp(candidate.modified_at):%Y-%m-%d %H:%M}）"
            for candidate in candidates
        )
        raise ValueError(f"发现多个存档，请用 --save-root 选择：\n{choices}")
    paths = "\n".join(f"  {path}" for path in checked)
    raise ValueError(f"未发现有效存档，请用 --save-root 指定。已检查：\n{paths}")


@dataclass(frozen=True)
class SettingsSnapshot:
    settings: Settings
    revision: str | None
    warning: str | None = None


class SettingsStore:
    def __init__(self, directory: Path | None = None):
        self.directory = directory if directory is not None else app_data_root()
        self.path = self.directory / "settings.json"

    def load(self) -> SettingsSnapshot:
        try:
            check_path(self.path)
            data = self.path.read_bytes()
        except FileNotFoundError:
            return SettingsSnapshot(Settings(), None)
        revision = hashlib.sha256(data).hexdigest()
        try:
            return SettingsSnapshot(parse_settings(json.loads(data)), revision)
        except (UnicodeError, ValueError) as error:
            return SettingsSnapshot(Settings(), revision, f"已采用默认设置，原设置文件已保留：{error}")

    def save(self, settings: Settings, expected_revision: str | None) -> SettingsSnapshot:
        data = {"schema_version": SETTINGS_SCHEMA, "revision": uuid.uuid4().hex, **asdict(settings)}
        for name in PATH_FIELDS:
            if data[name] is not None:
                data[name] = str(data[name])
        settings = parse_settings(data)
        settings.validate_locations()

        self.directory.mkdir(parents=True, exist_ok=True)
        lock_path = self.directory / "settings.lock"
        try:
            with lock_path.open("xb"):
                pass
        except FileExistsError:
            pass
        with locked_manifest(lock_path):
            if self.load().revision != expected_revision:
                raise ValueError("设置已在另一个页面中修改，请重新加载后再保存。")
            write_report(self.path, data, durable=True)
            return self.load()

    def remember_selection(self, snapshot: SettingsSnapshot, location: SaveLocation | None, source: Path) -> None:
        if snapshot.warning is not None:
            return
        settings = replace(snapshot.settings, download_root=source.resolve(strict=True))
        if location is not None:
            settings = replace(settings, save_path=location.path, save_is_copy=location.is_copy)
        if settings != snapshot.settings:
            self.save(settings, snapshot.revision)
