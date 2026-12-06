from __future__ import annotations

import errno
import hashlib
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import local
from time import sleep

from livery_paths import ImportBlocked, app_data_root, check_path, locked_manifest


class CacheBusy(ImportBlocked):
    pass


_thread = local()


def path_digest(path: Path) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()


@contextmanager
def cache_guard(*objects: Path, existing_only: bool = False, wait: bool = False):
    # Keep lock files outside the objects so Windows can remove an entire object while holding its lock.
    root = app_data_root().resolve() / "cache-locks"
    locks = {root / f"{path_digest(path)}.lock": path for path in objects}
    held = getattr(_thread, "held", set())
    _thread.held = held
    with ExitStack() as stack:
        for lock, path in sorted(locks.items()):
            if lock in held:
                continue
            if existing_only and not lock.exists(follow_symlinks=False):
                continue
            root.mkdir(parents=True, exist_ok=True)
            check_path(root, directory=True)
            if not existing_only:
                try:
                    with lock.open("xb"):
                        pass
                except FileExistsError:
                    pass
            while True:
                try:
                    stack.enter_context(locked_manifest(lock))
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN) or error.filename is not None:
                        raise
                    if not wait:
                        raise CacheBusy(f"缓存对象正在使用：{path}") from error
                    sleep(0.02)
                else:
                    break
            held.add(lock)
            stack.callback(held.remove, lock)
        yield
