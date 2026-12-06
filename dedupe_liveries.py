from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import defaultdict
from functools import cached_property
from pathlib import Path

from livery_cache_lock import cache_guard
from livery_paths import SaveLocation, check_path, describe_save, is_account, locked_manifest, validate_paths
from unpack_liveries import REQUIRED_FILES, UNIT_PATTERN, scan_batch


CHUNK_SIZE = 1024 * 1024


def same_bytes(left: Path, right: Path) -> bool:
    with left.open("rb") as first, right.open("rb") as second:
        while block := first.read(CHUNK_SIZE):
            if block != second.read(CHUNK_SIZE):
                return False
        return not second.read(1)


class LiveryFiles:
    def __init__(self, directory: Path):
        self.directory = directory
        self.sizes = tuple(check_path(directory / name).st_size for name in REQUIRED_FILES)

    @cached_property
    def sha256(self) -> dict[str, str]:
        digests = {}
        for name in REQUIRED_FILES:
            with (self.directory / name).open("rb") as stream:
                digests[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        return digests

    def matches(self, other: LiveryFiles) -> bool:
        return self.sizes == other.sizes and self.sha256 == other.sha256 and all(
            same_bytes(self.directory / name, other.directory / name) for name in REQUIRED_FILES
        )


def index_save(save_root: Path, carids: set[str]) -> dict[str, dict[str, LiveryFiles | None]]:
    by_car: dict[str, dict[str, LiveryFiles | None]] = defaultdict(dict)
    for directory in sorted(save_root.iterdir()):
        match = UNIT_PATTERN.fullmatch(directory.name)
        if not match or match[2] not in carids:
            continue
        try:
            check_path(directory, directory=True)
            files = LiveryFiles(directory)
        except (FileNotFoundError, ValueError):
            # A same-car name with missing or non-regular files is still relevant to review.
            files = None
        by_car[match[2]][directory.name] = files
    return by_car


def load_candidates(manifest: dict, batch: Path) -> dict[str, dict]:
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != 1
        or manifest.get("batch_id") != batch.name
        or not isinstance(manifest.get("candidates"), list)
    ):
        raise ValueError("Expected a version 1 unpacking manifest for this batch.")
    candidates = {}
    for entry in manifest["candidates"]:
        if not isinstance(entry, dict):
            raise ValueError("Invalid candidate in the unpacking manifest.")
        candidate_id = entry.get("id")
        target_name = entry.get("target_name")
        match = UNIT_PATTERN.fullmatch(target_name) if isinstance(target_name, str) else None
        digests = entry.get("sha256")
        if (
            not isinstance(candidate_id, str) or not re.fullmatch(r"[0-9]{6,}", candidate_id)
            or candidate_id in candidates or not match or match[1] != target_name
            or match[2] != entry.get("carid")
            or entry.get("staged_path") != f"candidates/{candidate_id}/{target_name}"
            or not isinstance(digests, dict) or digests.keys() != set(REQUIRED_FILES)
            or any(not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                   for digest in digests.values())
        ):
            raise ValueError(f"Invalid candidate in the unpacking manifest: {candidate_id!r}")
        candidates[candidate_id] = entry
    return candidates


def original_files(entry: dict, batch: Path) -> LiveryFiles:
    directory = batch / entry["staged_path"]
    check_path(directory.parent, directory=True)
    check_path(directory, directory=True)
    files = LiveryFiles(directory)
    if files.sha256 != entry["sha256"]:
        raise ValueError(f"Staged files differ from the original manifest: {directory}")
    return files


def plan_deduplication(candidates: dict[str, dict], batch: Path, save_root: Path, *, progress=None) -> list[dict]:
    total = len(candidates)
    if progress is not None:
        progress(0, total)
    staged = {candidate_id: original_files(entry, batch) for candidate_id, entry in candidates.items()}
    saved_by_car = index_save(save_root, {entry["carid"] for entry in candidates.values()})
    retained_by_car = defaultdict(list)
    results = []
    for candidate_id, entry in candidates.items():
        files = staged[candidate_id]
        carid = entry["carid"]
        saved_match = next((name for name, saved in saved_by_car[carid].items()
                            if saved is not None and files.matches(saved)), None)
        if saved_match is not None:
            results.append({**entry, "status": "duplicate_of_save", "save_directory": saved_match})
        else:
            retained_ids = retained_by_car[carid]
            batch_match = next((other for other in retained_ids if files.matches(staged[other])), None)
            if batch_match is not None:
                results.append({**entry, "status": "duplicate_in_batch", "retained_candidate_id": batch_match})
            else:
                retained_ids.append(candidate_id)
                results.append({**entry, "status": "pending_import"})
        if progress is not None:
            progress(len(results), total)

    for result in results:
        if result["status"] != "pending_import":
            continue
        carid = result["carid"]
        saved = list(saved_by_car[carid])
        staged_ids = [other for other in retained_by_car[carid] if other != result["id"]]
        result.update(same_car_save_directories=saved, same_car_candidate_ids=staged_ids)
        if saved or staged_ids:
            result["status"] = "review"
    return results


def write_report(path: Path, report: dict | list, *, durable: bool = False) -> None:
    temporary = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp", delete=False
    )
    temporary_path = Path(temporary.name)
    try:
        with temporary as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            if durable:
                stream.flush()
                os.fsync(stream.fileno())
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def cleanup_duplicates(report: dict, candidates: dict[str, dict], batch: Path, save_root: Path) -> None:
    entries = report["candidates"]
    if [entry.get("id") for entry in entries] != list(candidates):
        raise ValueError("Deduplication report does not match the candidate list.")
    retained = {entry["id"] for entry in entries if entry["status"] in {"review", "pending_import"}}
    to_remove = []
    for result in entries:
        entry = candidates[result["id"]]
        status = result["status"]
        if entry["id"] in retained:
            continue
        directory = batch / entry["staged_path"]
        try:
            check_path(directory.parent, directory=True)
        except FileNotFoundError:
            continue  # A previous cleanup attempt finished this candidate.
        if {file.name for file in directory.parent.iterdir()}.difference({directory.name}):
            raise ValueError(f"Unexpected files in a candidate directory: {directory.parent}")
        if not directory.exists(follow_symlinks=False):
            to_remove.append((directory, None))
            continue
        check_path(directory, directory=True)
        remaining = {file.name for file in directory.iterdir()}
        if remaining.difference(REQUIRED_FILES):
            raise ValueError(f"Unexpected files in a duplicate staging directory: {directory}")

        if status == "duplicate_in_batch":
            other_id = result.get("retained_candidate_id")
            if other_id not in retained or candidates[other_id]["carid"] != entry["carid"]:
                raise ValueError(f"Invalid retained candidate for {entry['id']}.")
            reference = original_files(candidates[other_id], batch)
        elif status == "duplicate_of_save":
            name = result.get("save_directory", "")
            match = UNIT_PATTERN.fullmatch(name)
            if not match or match[2] != entry["carid"]:
                raise ValueError(f"Invalid save directory for {entry['id']}.")
            check_path(save_root / name, directory=True)
            reference = LiveryFiles(save_root / name)
        else:
            raise ValueError(f"Unknown deduplication status: {status!r}")

        if reference.sha256 != entry["sha256"]:
            raise ValueError(f"The retained original has changed: {reference.directory}")
        for name in REQUIRED_FILES:
            if name in remaining:
                check_path(directory / name)
                if not same_bytes(directory / name, reference.directory / name):
                    raise ValueError(f"A staged duplicate has changed: {directory / name}")
        to_remove.append((directory, remaining))

    for directory, remaining in to_remove:
        if remaining is not None:
            for name in REQUIRED_FILES:
                if name in remaining:
                    (directory / name).unlink()
            directory.rmdir()
        directory.parent.rmdir()


def dedupe_location(report: dict) -> tuple[SaveLocation, Path]:
    if not isinstance(report, dict):
        raise ValueError("批次绑定的存档记录格式无效。")
    save_root = Path(report["save_root"])
    save_path = Path(report.get("save_path", save_root))
    if not save_root.is_absolute() or not save_path.is_absolute():
        raise ValueError("查重报告中的存档路径无效。")
    copy = report.get("save_copy")
    if "save_copy" in report and type(copy) is not bool:
        raise ValueError("查重报告中的存档类型无效。")
    if copy is None:
        account = save_root.parent.parent
        copy = not is_account(account)
        if not copy and save_path == save_root:
            save_path = account / "current" / "ContainersRoot"
    location = describe_save(save_path, copy=copy, recorded=True)
    location.verify_binding(save_root)
    return location, save_root


def validate_dedupe(report: dict, identity: dict, candidates: dict[str, dict]) -> None:
    statuses = ("duplicate_in_batch", "duplicate_of_save", "review", "pending_import")
    if (not isinstance(report, dict) or any(report.get(key) != value for key, value in identity.items())
            or type(report.get("cleanup_complete")) is not bool
            or not isinstance(report.get("candidates"), list)
            or any(not isinstance(entry, dict) or entry.get("status") not in statuses for entry in report["candidates"])
            or [entry.get("id") for entry in report["candidates"]] != list(candidates)):
        raise ValueError("查重报告与本批次清单或存档不匹配。")


def deduplicate_batch(manifest_path: Path, save_root: Path, *, backed_up_save: Path | None = None,
                      save_copy: bool | None = None, expected_save: Path | None = None, progress=None) -> Path:
    if manifest_path.name != "manifest.json":
        raise ValueError("Select the manifest.json of one unpacking batch.")
    batch = manifest_path.parent.resolve(strict=True)
    save_path = save_root.absolute()
    if save_copy is None:
        save_root = save_path.resolve(strict=True)
    else:
        location = describe_save(save_path, copy=save_copy)
        save_path, save_root = location.path, location.active_root()
        validate_paths(staging=batch, save=location.account)
    if backed_up_save is not None and save_root != backed_up_save:
        raise ValueError("备份后当前存档版本已切换，请重新运行完整流程。")
    if expected_save is not None and save_root != expected_save:
        raise ValueError("当前存档版本已切换，请重新核对存档位置。")
    check_path(save_root, directory=True)
    if batch.is_relative_to(save_root) or save_root.is_relative_to(batch):
        raise ValueError("The save and batch directories must be separate.")
    check_path(batch / "candidates", directory=True)
    report_path = batch / "dedupe.json"
    with cache_guard(batch), locked_manifest(batch / manifest_path.name) as manifest_data:
        manifest = json.loads(manifest_data)
        candidates = load_candidates(manifest, batch)
        if "backed_up_save" in manifest:
            recorded, recorded_root = dedupe_location(manifest["backed_up_save"])
            if (save_path, save_root, save_copy) != (recorded.path, recorded_root, recorded.is_copy):
                raise ValueError("本批全备绑定的存档或版本已变化，请重新运行完整流程。")
            backed_up_save = recorded_root
        if save_copy is not None:
            validate_paths(download=Path(manifest["source_root"]), staging=batch, save=location.account)
        identity = {
            "schema_version": 1,
            "batch_id": batch.name,
            "manifest_sha256": hashlib.sha256(manifest_data).hexdigest(),
            "save_root": str(save_root),
        }
        if report_path.exists(follow_symlinks=False):
            check_path(report_path)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            validate_dedupe(report, identity, candidates)
            if "save_copy" in report and save_copy is not None and report["save_copy"] != save_copy:
                raise ValueError("本批次已绑定不同的存档类型。")
            if report.get("cleanup_complete") is True:
                return report_path
        else:
            report = {
                **identity,
                "save_path": str(save_path),
                **({"save_copy": save_copy} if save_copy is not None else {}),
                **({"backup_required": True} if backed_up_save is not None else {}),
                "cleanup_complete": False,
                "candidates": plan_deduplication(candidates, batch, save_root, progress=progress),
            }
            write_report(report_path, report)

        cleanup_duplicates(report, candidates, batch, save_root)
        report["cleanup_complete"] = True
        write_report(report_path, report)
    return report_path


def main() -> int:
    from import_liveries import SaveAccount
    from livery_settings import SettingsStore, select_save

    parser = argparse.ArgumentParser(description="Check a staged FH6 batch or unpack and check new downloads.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("manifest", type=Path, nargs="?", help="manifest.json of the batch to check")
    source.add_argument("--source", type=Path, help="Unpack downloads from this directory before checking the new batch")
    parser.add_argument("--staging-root", type=Path, help="Parent directory for new batches when using --source")
    parser.add_argument("--save-root", type=Path, help="ContainersRoot to compare (read-only)")
    parser.add_argument("--save-copy", action="store_true", help="Use a standalone ContainersRoot copy")
    args = parser.parse_args()
    if args.staging_root is not None and args.source is None:
        parser.error("--staging-root requires --source")
    if args.save_copy and args.save_root is None:
        parser.error("--save-copy requires --save-root")

    scan_errors = 0
    try:
        snapshot = SettingsStore().load()
        if snapshot.warning:
            print(snapshot.warning, file=sys.stderr)
        settings = snapshot.settings
        location = select_save(settings, args.save_root, copy=args.save_copy)
        manifest = args.manifest
        if manifest is not None and not (manifest.parent / "dedupe.json").is_file():
            SaveAccount(location.active_root(), settings.backup_root, location, "").check_idle()
        if args.source is not None:
            staging = args.staging_root or settings.staging_root
            validate_paths(download=args.source, staging=staging, backup=settings.backup_root, save=location.account)
            SaveAccount(location.active_root(), settings.backup_root, location, "", staging=staging).check_idle()
            manifest = scan_batch(args.source, staging, limits=settings.unpack_limits, manifest_fields={
                "backup_root": str(settings.backup_root.resolve()),
                "similarity_threshold": settings.similarity_threshold,
            })
            scan = json.loads(manifest.read_bytes())
            scan_errors = len(scan["errors"])
            print(f"Archives scanned: {scan['archives_scanned']}")
            print(f"Candidates staged: {len(scan['candidates'])}")
            print(f"Scan errors: {scan_errors}")
            print(f"Manifest: {manifest}")
        report_path = deduplicate_batch(manifest, location.path, save_copy=location.is_copy)
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1

    for status in ("duplicate_of_save", "duplicate_in_batch", "review", "pending_import"):
        print(f"{status}: {sum(entry['status'] == status for entry in report['candidates'])}")
    print(f"Report: {report_path}")
    return int(bool(scan_errors))


if __name__ == "__main__":
    raise SystemExit(main())
