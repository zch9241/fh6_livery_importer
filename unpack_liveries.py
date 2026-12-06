from __future__ import annotations

import argparse
import hashlib
import json
import locale
import os
import re
import shutil
import stat
import subprocess
import sys
import stat
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

from livery_cache_lock import cache_guard
from livery_paths import DEFAULT_STAGING_ROOT, validate_paths


REQUIRED_FILES = ("bigThumb.webp", "C_livery", "header")
ARCHIVE_SUFFIXES = {".zip", ".rar", ".7z"}
UNIT_PATTERN = re.compile(r"(Livery_([0-9]{4})_[0-9]{14})(?:\s*\([0-9]+\))?")
BATCH_PREFIX = "livery-batch-"
MIB = 1024 ** 2
DISK_RESERVE = 128 * MIB
EXTRACTOR_LOG_LIMIT = 32 * MIB
EXTRACTOR_POLL_SECONDS = 0.1


@dataclass(frozen=True)
class UnpackLimits:
    max_bytes: int = 2048 * MIB
    max_files: int = 25_000
    max_depth: int = 4
    timeout_seconds: int = 120

    def __post_init__(self) -> None:
        for value, maximum in zip(asdict(self).values(), (2 ** 40, 1_000_000, 16, 3600), strict=True):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("解包限制超出允许范围。")


DEFAULT_UNPACK_LIMITS = UnpackLimits()


class UnpackBudgetExceeded(ValueError):
    pass


class UnpackBudget:
    def __init__(self, limits: UnpackLimits):
        self.limits = limits
        self.bytes = 0
        self.files = 0
        self.directories = 0

    def check(self, size: int, files: int, directories: int = 0) -> None:
        if self.bytes + size > self.limits.max_bytes:
            raise UnpackBudgetExceeded(f"达到批次展开字节上限（{self.limits.max_bytes} 字节）。")
        if self.files + files > self.limits.max_files:
            raise UnpackBudgetExceeded(f"达到批次展开文件数上限（{self.limits.max_files} 个）。")
        if self.directories + directories > self.limits.max_files:
            raise UnpackBudgetExceeded(f"达到批次展开目录数上限（{self.limits.max_files} 个）。")

    def charge(self, size: int, files: int, directories: int = 0) -> None:
        self.bytes += size
        self.files += files
        self.directories += directories


def check_disk(path: Path, size: int = 0) -> None:
    if shutil.disk_usage(path).free - size < DISK_RESERVE:
        raise UnpackBudgetExceeded(f"暂存卷空间不足，至少需保留 {DISK_RESERVE // MIB} MiB 可用空间。")


def required_file_errors(directory: Path) -> list[str]:
    problems = []
    for name in REQUIRED_FILES:
        try:
            if not stat.S_ISREG((directory / name).lstat().st_mode):
                problems.append(f"{name} 不是普通文件。")
        except FileNotFoundError:
            problems.append(f"缺少 {name}。")
        except OSError as error:
            problems.append(f"无法检查 {name}：{error}")
    return problems


def member_path(name: str) -> Path:
    unsafe_windows_name = getattr(os.path, "isreserved", lambda _: False)
    relative = Path(name.replace("\\", "/"))
    if (
        not relative.parts or relative.anchor or PureWindowsPath(name).drive or ".." in relative.parts
        or any(unsafe_windows_name(part) or ":" in part for part in relative.parts)
        or (os.name == "nt" and any(part.endswith((" ", ".")) for part in relative.parts))
    ):
        raise ValueError(f"压缩包内的路径无效：{name!r}")
    return relative


def extract_zip(archive: Path, destination: Path, budget: UnpackBudget) -> None:
    directories = {destination}
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            target = destination / member_path(member.filename)
            is_directory = member.filename.endswith(("/", "\\"))
            parent = target if is_directory else target.parent
            new_dirs = []
            while parent not in directories:
                new_dirs.append(parent)
                parent = parent.parent
            budget.check(0, int(not is_directory), len(new_dirs))
            check_disk(destination)
            for directory in reversed(new_dirs):
                directory.mkdir()
                directories.add(directory)
                budget.charge(0, 0, 1)
            if is_directory:
                continue
            # Materialize file entries as ordinary files, never as links.
            with package.open(member) as source, target.open("xb") as output:
                budget.charge(0, 1)
                while block := source.read(min(MIB, budget.limits.max_bytes - budget.bytes + 1)):
                    budget.check(len(block), 0)
                    check_disk(destination, len(block))
                    budget.charge(output.write(block), 0)


def extractor_text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Windows tar can still write using the ANSI code page when stdout is redirected.
        return data.decode(locale.getencoding(), errors="replace")


def run_extractor(command: list[str], log, deadline: float, timeout_seconds: int, monitor) -> None:
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            while True:
                status = process.poll()
                if os.fstat(log.fileno()).st_size > EXTRACTOR_LOG_LIMIT:
                    raise ValueError("外部解包器输出超过限制。")
                monitor()
                if status is not None:
                    if status:
                        log.seek(max(0, os.fstat(log.fileno()).st_size - 4096))
                        raise ValueError(extractor_text(log.read()).strip() or f"外部解包器退出码：{status}")
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError(f"外部解包超过 {timeout_seconds} 秒。")
                try:
                    process.wait(timeout=min(remaining, EXTRACTOR_POLL_SECONDS))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def preflight_members(listing, budget: UnpackBudget, destination: Path) -> None:
    size = files = 0
    directories = {Path(".")}
    seen_files = set()
    listing.seek(0)
    for line in listing:
        # bsdtar -tv --numeric-owner prints mode, links, uid, gid, size, date and path.
        fields = line.rstrip(b"\r\n").split(maxsplit=8)
        if (len(fields) != 9 or not re.fullmatch(rb"[d-][rwxstST-]{9}", fields[0])
                or not fields[4].isdigit() or b" link to " in fields[8]):
            raise ValueError("外部压缩包含不支持的条目或无法读取条目清单。")
        name = extractor_text(fields[8])
        is_directory = fields[0].startswith(b"d")
        if is_directory and name.rstrip("/") == ".":
            continue
        path = member_path(name)
        if path in seen_files or (not is_directory and path in directories):
            raise ValueError("外部压缩包包含重复文件或冲突路径。")
        if not is_directory:
            seen_files.add(path)
            size += int(fields[4])
            files += 1
        for directory in ((path, *path.parents) if is_directory else path.parents):
            if directory in seen_files:
                raise ValueError("外部压缩包包含冲突路径。")
            directories.add(directory)
            budget.check(size, files, len(directories) - 1)
    check_disk(destination, size)


def extracted_usage(destination: Path, budget: UnpackBudget, *, enforce: bool) -> tuple[int, int, int]:
    size = files = directories = 0
    pending = [destination]
    while pending:
        for path in pending.pop().iterdir():
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("外部压缩包包含链接或重解析点。")
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
                directories += 1
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                size += info.st_size
                files += 1
            else:
                raise ValueError("外部压缩包包含链接或非普通文件。")
            if enforce:
                budget.check(size, files, directories)
    return size, files, directories


def extract_archive(archive: Path, destination: Path, budget: UnpackBudget) -> None:
    check_disk(destination)
    if archive.suffix.lower() == ".zip":
        extract_zip(archive, destination, budget)
        return

    # Windows' built-in tar is bsdtar, which also reads RAR and 7z.
    extractor = shutil.which("bsdtar") or shutil.which("tar")
    if not extractor:
        raise ValueError("RAR and 7z extraction requires bsdtar on PATH.")
    timeout = budget.limits.timeout_seconds
    deadline = time.monotonic() + timeout
    original = archive.stat()
    with tempfile.TemporaryFile(dir=destination.parent) as listing:
        run_extractor([extractor, "-tvf", str(archive), "--numeric-owner"], listing, deadline, timeout,
                      lambda: check_disk(destination))
        preflight_members(listing, budget, destination)
    current = archive.stat()
    if (current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
            original.st_ino, original.st_size, original.st_mtime_ns, original.st_ctime_ns):
        raise ValueError("压缩包在预检后已变化。")
    if time.monotonic() >= deadline:
        raise ValueError(f"外部解包超过 {timeout} 秒。")

    def monitor_output() -> None:
        check_disk(destination)
        extracted_usage(destination, budget, enforce=True)

    with tempfile.TemporaryFile(dir=destination.parent) as log:
        try:
            run_extractor(
                [extractor, "-xkmf", str(archive), "-C", str(destination),
                 "--no-same-owner", "--no-same-permissions"],
                log, deadline, timeout, monitor_output,
            )
        finally:
            budget.charge(*extracted_usage(destination, budget, enforce=False))


def provenance(archives: tuple[str, ...], directory_path: str) -> dict:
    return {
        "source_archive": archives[0] if archives else None,
        "nested_archives": list(archives[1:]),
        "directory_path": directory_path,
    }


def scan_summary(manifest: dict) -> dict:
    errors = manifest.get("errors", [])
    if not isinstance(errors, list) or any(
        not isinstance(error, dict) or not isinstance(error.get("message"), str)
        or not isinstance(error.get("source_archive"), (str, type(None)))
        or not isinstance(error.get("directory_path", "."), str)
        or not isinstance(error.get("nested_archives", []), list)
        or any(not isinstance(name, str) for name in error.get("nested_archives", []))
        for error in errors
    ):
        raise ValueError("解包清单的错误记录格式无效。")
    return {
        "candidate_count": len(manifest["candidates"]),
        "archives_scanned": manifest.get("archives_scanned", 0),
        "errors": errors,
    }


class BatchScanner:
    def __init__(self, source_root: Path, staging_root: Path, batch: Path, excluded_roots: tuple[Path, ...],
                 limits: UnpackLimits, progress: Callable[[int, int, int], None] | None = None):
        self.excluded_roots = {source_root / "result", staging_root, DEFAULT_STAGING_ROOT, *excluded_roots}
        self.batch = batch
        self.archives_scanned = 0
        self.candidates: list[dict] = []
        self.errors: list[dict] = []
        self.progress = progress
        self.budget = UnpackBudget(limits)
        self.stop_reason: str | None = None

    def notify_progress(self) -> None:
        if self.progress is not None:
            self.progress(self.archives_scanned, len(self.candidates), len(self.errors))

    def collect(
        self, directory: Path, original_name: str, name_match: re.Match[str],
        archives: tuple[str, ...], directory_path: str,
    ) -> None:
        target_name, carid = name_match.groups()
        candidate_id = f"{len(self.candidates) + 1:06d}"
        staged_path = Path("candidates") / candidate_id / target_name
        staged_dir = self.batch / staged_path
        digests = {}
        try:
            check_disk(self.batch, sum((directory / name).stat().st_size for name in REQUIRED_FILES))
            staged_dir.mkdir(parents=True)
            try:
                for name in REQUIRED_FILES:
                    staged_file = staged_dir / name
                    with (directory / name).open("rb") as source, staged_file.open("xb") as output:
                        while block := source.read(MIB):
                            check_disk(staged_dir, len(block))
                            output.write(block)
                    with staged_file.open("rb") as stream:
                        digests[name] = hashlib.file_digest(stream, "sha256").hexdigest()
            except (OSError, UnpackBudgetExceeded):
                shutil.rmtree(staged_dir.parent)
                raise
        except (OSError, UnpackBudgetExceeded) as error:
            if isinstance(error, UnpackBudgetExceeded):
                self.stop_reason = str(error)
            self.record_error(archives, directory_path, str(error))
            return

        self.candidates.append({
            "id": candidate_id,
            **provenance(archives, directory_path),
            "original_name": original_name,
            "target_name": target_name,
            "carid": carid,
            "staged_path": staged_path.as_posix(),
            "sha256": digests,
        })
        self.notify_progress()

    def record_error(self, archives: tuple[str, ...], directory: str, message: str, *, code: str = "scan_error") -> None:
        self.errors.append({**provenance(archives, directory), "code": code, "message": message})
        self.notify_progress()

    def scan_archive(self, path: Path, scan_root: Path, archives: tuple[str, ...]) -> None:
        archives = (*archives, path.relative_to(scan_root).as_posix())
        if self.stop_reason:
            self.record_error(archives, ".", f"未处理：{self.stop_reason}", code="archive_skipped")
            return
        if len(archives) > self.budget.limits.max_depth:
            self.record_error(archives, ".", f"未处理：超过压缩包嵌套深度上限（{self.budget.limits.max_depth} 层）。",
                              code="depth_limit")
            return
        self.archives_scanned += 1
        with tempfile.TemporaryDirectory(prefix="unpack-", dir=self.batch) as work_dir:
            extracted = Path(work_dir)
            try:
                extract_archive(path, extracted, self.budget)
            except UnpackBudgetExceeded as error:
                self.stop_reason = str(error)
                self.record_error(archives, ".", self.stop_reason, code="budget_exceeded")
                return
            except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile) as error:
                self.record_error(archives, ".", str(error) or type(error).__name__)
                return

            self.notify_progress()

            # Some archives take their livery name from the filename and store
            # the three required files at the archive root.
            name_match = UNIT_PATTERN.fullmatch(path.stem)
            self.scan_directory(extracted, extracted, archives, archive_match=name_match, archive_name=path.stem)

    def scan_directory(self, path: Path, scan_root: Path, archives: tuple[str, ...] = (), *,
                       archive_match: re.Match[str] | None = None, archive_name: str = "") -> None:
        if not archives and (
            path in self.excluded_roots
            or (path.name.startswith(BATCH_PREFIX) and (path / "candidates").is_dir())
        ):
            return

        relative = path.relative_to(scan_root).as_posix()
        name_match = archive_match if archives and path == scan_root else UNIT_PATTERN.fullmatch(path.name)
        problems = required_file_errors(path) if name_match else []
        previous_count = len(self.candidates)
        previous_errors = len(self.errors)
        if name_match and not problems:
            self.collect(path, archive_name or path.name, name_match, archives, relative)
            if not archive_match:
                return

        try:
            children = sorted(path.iterdir())
        except OSError as error:
            self.record_error(archives, path.relative_to(scan_root).as_posix(), str(error))
            return
        for child in children:
            if child.is_symlink() or getattr(child, "is_junction", lambda: False)():
                continue
            if child.is_dir():
                self.scan_directory(child, scan_root, archives)
            elif child.suffix.lower() in ARCHIVE_SUFFIXES and child.is_file():
                self.scan_archive(child, scan_root, archives)
        if problems and (len(problems) < len(REQUIRED_FILES)
                         or (len(self.candidates) == previous_count and len(self.errors) == previous_errors)):
            self.record_error(archives, relative, "涂装文件不完整：" + " ".join(problems), code="invalid_livery")


def scan_batch(source_root: Path, staging_root: Path = DEFAULT_STAGING_ROOT, *,
               before_scan: Callable[[Path], None] | None = None, excluded_roots: tuple[Path, ...] = (),
               manifest_fields: dict | None = None, progress: Callable[[int, int, int], None] | None = None,
               limits: UnpackLimits = DEFAULT_UNPACK_LIMITS) -> Path:
    source_root = source_root.resolve(strict=True)
    staging_root = staging_root.resolve()
    if not source_root.is_dir():
        raise NotADirectoryError(source_root)
    if source_root == staging_root:
        raise ValueError("Choose a different directory for the staging root.")

    staging_root.mkdir(parents=True, exist_ok=True)
    check_disk(staging_root)
    timestamp = datetime.now(timezone.utc)
    batch = Path(tempfile.mkdtemp(prefix=f"{BATCH_PREFIX}{timestamp:%Y%m%dT%H%M%SZ}-", dir=staging_root))
    manifest = batch / "manifest.json"
    if before_scan is not None:
        before_scan(batch)
    with cache_guard(batch):
        (batch / "candidates").mkdir()
        scanner = BatchScanner(source_root, staging_root, batch, excluded_roots, limits, progress)
        scanner.scan_directory(source_root, source_root)
        pending_manifest = manifest.with_suffix(".tmp")
        pending_manifest.write_text(json.dumps({
            **(manifest_fields or {}),
            "schema_version": 1,
            "batch_id": batch.name,
            "created_at": timestamp.isoformat(),
            "source_root": str(source_root),
            "archives_scanned": scanner.archives_scanned,
            "unpack_limits": asdict(limits),
            "candidates": scanner.candidates,
            "errors": scanner.errors,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending_manifest.replace(manifest)
    return manifest


def main() -> int:
    from livery_settings import SettingsStore

    parser = argparse.ArgumentParser(description="Scan FH6 livery downloads into a new batch.")
    parser.add_argument("source", type=Path, help="Directory containing downloaded liveries")
    parser.add_argument("--staging-root", type=Path,
                        help="Parent directory for new batch folders (default: staging beside the script)")
    args = parser.parse_args()

    try:
        snapshot = SettingsStore().load()
        if snapshot.warning:
            print(snapshot.warning, file=sys.stderr)
        settings = snapshot.settings
        staging = args.staging_root or settings.staging_root
        validate_paths(download=args.source, staging=staging)
        manifest = scan_batch(args.source, staging, limits=settings.unpack_limits, manifest_fields={
            "similarity_threshold": settings.similarity_threshold,
        })
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1

    report = json.loads(manifest.read_text(encoding="utf-8"))
    print(f"Archives scanned: {report['archives_scanned']}")
    print(f"Candidates staged: {len(report['candidates'])}")
    print(f"Scan errors: {len(report['errors'])}")
    print(f"Manifest: {manifest}")
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
