from __future__ import annotations

import ctypes
import os
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
DEFAULT_STAGING_ROOT = PROJECT_ROOT / "staging"
DEFAULT_BACKUP_ROOT = PROJECT_ROOT / "backup"
STEAM_SAVE_PATH = Path("XboxGames/GameSave/pgs")


class ImportBlocked(ValueError):
    pass


def app_data_root() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / ".local" / "share") / "FH6LiveryImporter"


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def check_path(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or is_link(info):
        raise ValueError(f"Expected an ordinary {'directory' if directory else 'file'}: {path}")
    return info


@contextmanager
def locked_manifest(manifest_path: Path):
    check_path(manifest_path)
    with manifest_path.open("rb") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0, os.SEEK_END)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            stream.seek(0)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield stream.read()


def is_account(path: Path) -> bool:
    return (path.name.casefold().startswith("u_") and len(path.name) > 2
            and path.parent.name.casefold() == "pgs")


@dataclass(frozen=True)
class SaveLocation:
    path: Path
    account: Path
    is_copy: bool

    def active_root(self) -> Path:
        try:
            account = self.account
            if account.resolve(strict=True) != account or is_link(account.lstat()) or not account.is_dir():
                raise ImportBlocked(f"存档根必须是普通目录：{account}")
            if self.is_copy:
                return account
            current = account / "current"
            current.lstat()
            if not (current.is_junction() or current.is_symlink()):
                raise ImportBlocked(f"存档 current 必须是指向账号内版本的联接：{current}")
            version = current.resolve(strict=True)
            if version.parent != account:
                raise ImportBlocked(f"存档 current 指向账号外或无效的版本目录：{current}")
            expected = version / "ContainersRoot"
            root = self.path.resolve(strict=True)
            if root != expected or is_link(expected.lstat()) or not expected.is_dir():
                raise ImportBlocked(f"存档版本内缺少普通的 ContainersRoot 目录：{expected}")
            return root
        except FileNotFoundError as error:
            raise ImportBlocked(f"当前存档版本已切换或暂不可读取，请检查 {self.path} 后刷新。") from error

    def verify_binding(self, root: Path) -> None:
        if not root.is_absolute() or ".." in root.parts or root.name.casefold() != "containersroot":
            raise ImportBlocked(f"批次中绑定的存档路径无效：{root}")
        if self.is_copy:
            valid = root == self.account
        else:
            valid = root.parent.parent == self.account and root.parent.name.casefold() != "current"
        if not valid:
            raise ImportBlocked(f"批次中绑定的存档版本不属于该账号：{root}")


def describe_save(path: Path, *, copy: bool = False, recorded: bool = False) -> SaveLocation:
    """Describe the logical target even if a recorded account is temporarily absent."""
    path = path.absolute()
    if path.name.casefold() != "containersroot" or ".." in path.parts:
        raise ImportBlocked(f"请选择 ContainersRoot 存档目录：{path}")
    if copy:
        if not recorded:
            if is_link(path.lstat()):
                raise ImportBlocked(f"存档副本不能是联接：{path}")
            path = path.resolve(strict=True)
        if any(is_account(parent) for parent in path.parents):
            raise ImportBlocked(f"游戏账号内的版本不能作为独立存档副本：{path}")
        return SaveLocation(path, path, True)
    if path.parent.name.casefold() != "current" or not is_account(path.parent.parent):
        raise ImportBlocked("请选择账号的 current/ContainersRoot，或显式选择使用存档副本。")
    account = path.parent.parent
    if not recorded:
        if is_link(account.lstat()):
            raise ImportBlocked(f"游戏账号目录不能是联接：{account}")
        account = account.resolve(strict=True)
        path = account / "current" / "ContainersRoot"
    return SaveLocation(path, account, False)


def validate_paths(*, download: Path | None = None, staging: Path | None = None, backup: Path | None = None,
                   save: Path | None = None, state: Path | None = None) -> None:
    paths = (("下载目录", download), ("暂存位置", staging), ("备份目录", backup),
             ("存档范围", save), ("账号状态目录", state))
    resolved = [(label, path.resolve()) for label, path in paths if path is not None]
    for index, (label, path) in enumerate(resolved):
        for other_label, other in resolved[index + 1:]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ImportBlocked(f"{label}与{other_label}必须是独立目录：{path}、{other}")


@dataclass(frozen=True)
class SaveCandidate:
    location: SaveLocation
    root: Path
    modified_at: float


def fixed_drives() -> list[Path]:
    if os.name != "nt":
        return []
    kernel = ctypes.windll.kernel32
    drives = kernel.GetLogicalDrives()
    roots = [f"{chr(65 + i)}:\\" for i in range(26) if drives & (1 << i)]
    return [Path(root) for root in roots if kernel.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3]


def detect_saves(last_path: Path | None = None, *, last_is_copy: bool = False,
                 errors: list[str] | None = None) -> tuple[list[SaveCandidate], list[Path]]:
    candidates: dict[Path, SaveCandidate] = {}
    checked = []

    def add(path: Path, *, copy: bool = False) -> None:
        try:
            location = describe_save(path, copy=copy)
            root = location.active_root()
            candidates[location.account] = SaveCandidate(location, root, root.stat().st_mtime)
        except (OSError, ValueError) as error:
            if errors is not None:
                errors.append(f"{path}：{error}")

    if last_path is not None:
        checked.append(last_path)
        add(last_path, copy=last_is_copy)
    if os.name == "nt":
        known_drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
        roots = dict.fromkeys(drive / STEAM_SAVE_PATH for drive in [known_drive, *fixed_drives()])
        for root in roots:
            checked.append(root)
            try:
                accounts = sorted(root.iterdir())
            except FileNotFoundError:
                continue
            except OSError as error:
                if errors is not None:
                    errors.append(f"{root}：{error}")
                continue
            for account in accounts:
                if is_account(account):
                    add(account / "current" / "ContainersRoot")
    return list(candidates.values()), checked
