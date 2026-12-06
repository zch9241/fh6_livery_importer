from __future__ import annotations

import re
from collections.abc import Iterable
from hashlib import sha256
from os import scandir
from pathlib import Path

from livery_paths import SaveLocation, check_path, is_link


# Save entries follow the Viewer naming rule, including _m variants and Steam parts.
SAVE_LIVERY = re.compile(r"Livery_(\d{3,6})(?:_m\d+)?_\d{14}(?:\.(.+))?")
LAYOUT_FILES = {"header", "C_livery", "bigThumb.webp"}


def layout_snapshot(location: SaveLocation) -> tuple[Path, str]:
    root = location.active_root()
    identity = check_path(root, directory=True)
    entries = []
    with scandir(root) as items:
        for item in items:
            if not SAVE_LIVERY.fullmatch(item.name):
                continue
            if item.is_dir(follow_symlinks=False) and not is_link(item.stat(follow_symlinks=False)):
                entries.append((item.name,))
                with scandir(item.path) as parts:
                    for part in parts:
                        if part.name in LAYOUT_FILES:
                            info = Path(part.path).lstat()
                            entries.append((f"{item.name}/{part.name}", info.st_ino, info.st_mtime_ns,
                                            info.st_size, info.st_mode))
            else:
                info = Path(item.path).lstat()
                entries.append((item.name, info.st_ino, info.st_mtime_ns, info.st_size, info.st_mode))
    current = check_path(root, directory=True)
    signature = (identity.st_dev, identity.st_ino, identity.st_mtime_ns)
    if location.active_root() != root or signature != (current.st_dev, current.st_ino, current.st_mtime_ns):
        raise ValueError("读取期间存档已变化，请刷新。")
    revision = sha256(repr((str(root), signature, sorted(entries))).encode()).hexdigest()
    return root, revision


def read_game_layout(save_root: Path) -> tuple[int, dict[str, tuple[int, int]]]:
    """Return total columns and each ordinary livery's 1-based (row, column)."""
    cars_by_name = {}
    for path in save_root.iterdir():
        match = SAVE_LIVERY.fullmatch(path.name)
        if match is None:
            continue
        carid, part = match.groups()
        if path.is_dir():
            name = path.name
        elif path.is_file():
            name = path.name.removesuffix(f".{part}") if part else path.name
        else:
            continue
        cars_by_name[name] = int(carid)

    ordered = sorted(cars_by_name, key=lambda name: (cars_by_name[name], name))
    positions = {}
    for index, name in enumerate(ordered):
        column, row = divmod(index, 2)
        positions[name] = (row + 1, column + 1)
    return (len(ordered) + 1) // 2, positions


def game_order_revision(save_root: Path, entries: Iterable[str]) -> str:
    info = check_path(save_root, directory=True)
    return sha256(repr((str(save_root), info.st_dev, info.st_ino, tuple(entries))).encode()).hexdigest()


def shortest_key_path(row: int, column: int, total_columns: int) -> list[tuple[str, int]]:
    """Navigate from (1, 1), using the top row even when the last column has no bottom cell."""
    if row not in (1, 2) or not 1 <= column <= total_columns:
        raise ValueError("游戏内位置超出范围。")

    keys = []
    right = column - 1
    left = total_columns - right
    if right:
        keys.append(("→", right) if right <= left else ("←", left))
    if row == 2:
        keys.append(("↓", 1))
    return keys
