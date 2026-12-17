from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import secrets
import sys
import tempfile
import webbrowser
import zipfile
from collections import OrderedDict, defaultdict
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import livery_generation
import livery_preview
from dedupe_liveries import (
    LiveryFiles, check_path, dedupe_location, deduplicate_batch, locked_manifest, load_candidates, validate_dedupe,
    write_report,
)
from import_liveries import (
    ImportBlocked, OldVersionChanged, SaveAccount, SaveImporter, entry_id, old_version_problem, plan_token,
)
from livery_cache_lock import cache_guard
from livery_console import logger
from livery_metadata import (
    AUTHOR_FILES, StagedAuthorEdits, author_change, author_diagnostics, author_key, parse_header,
    read_car_names, read_header, save_authors,
)
from livery_navigation import FOCUS_WAIT_SECONDS, game_running, send_game_keys
from livery_paths import DEFAULT_BACKUP_ROOT, describe_save, validate_paths
from livery_positions import game_order_revision, read_game_layout, shortest_key_path
from livery_settings import DEFAULT_SIMILARITY_THRESHOLD, SettingsStore, appearance, select_save
from livery_vinyls import MAX_LIVERY_BYTES, Vinyls, compare_vinyls, read_livery_payload
from restore_liveries import SaveRestorer
from save_author_tools import SaveAuthorTool
from unpack_liveries import (
    DEFAULT_UNPACK_LIMITS, REQUIRED_FILES, UNIT_PATTERN, UnpackBudget, UnpackLimits, extract_archive,
    scan_batch, scan_summary,
)
from wheel_navigator_service import (
    NavigatorPage, overlay_command, read_calibration, read_location_completions, records_path, start_overlay,
)


ACTIONS = {"approve", "skip", "remove", "reset"}
SAVED_ACTIONS = (ACTIONS - {"reset"}) | {"defer"}  # Legacy batch history.
EXCLUDED_ACTIONS = {"skip", "defer"}
RETAINED = {"review", "pending_import"}
RESTORE_ACTIONS = {"preview_restore", "commit_restore", "resume_restore", "cancel_restore"}
UI_DIRECTORY = Path(__file__).with_name("review_ui")
MATERIAL_DIRECTORY = Path(__file__).with_name("material_ui")
BEER_CDN = "https://cdn.jsdelivr.net/npm/beercss@5.0.3/dist/cdn"
MATERIAL_FONTS = tuple(f"material-symbols-{style}.woff2" for style in ("outlined", "rounded", "sharp", "subset"))
MATERIAL_ASSETS = {
    "material/beer-5.0.3.min.css": ("beer-5.0.3.min.css", "text/css; charset=utf-8"),
    "material/tokens.css": ("tokens.css", "text/css; charset=utf-8"),
    "material/theme.css": ("theme.css", "text/css; charset=utf-8"),
    "material/components.css": ("components.css", "text/css; charset=utf-8"),
    "material/layout.css": ("layout.css", "text/css; charset=utf-8"),
    "material/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
    **{f"material/{filename}": (filename, "font/woff2") for filename in MATERIAL_FONTS},
}
CONTENT_SECURITY_POLICY = (
    f"default-src 'self'; style-src 'self' {BEER_CDN}/beer.min.css; "
    f"font-src 'self' {' '.join(f'{BEER_CDN}/{filename}' for filename in MATERIAL_FONTS)}; "
    "frame-ancestors 'none'; base-uri 'none'"
)
VinylKey = tuple[int, str]
AnalysisKey = tuple[VinylKey, tuple[int, int]]
LiveryLocation = tuple[Path, str, str]
VINYL_CACHE_ENTRIES = 128
VINYL_CACHE_RECORDS = 1_200_000
SIMILARITY_CACHE_PAIRS = 16_384
PARALLEL_DECODE_MINIMUM = 8


class ReviewConflict(ValueError):
    pass


def header_metadata(raw: bytes) -> dict:
    return parse_header(raw).card_fields()


def digest_file(path: Path) -> str:
    check_path(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class DecodedVinyl:
    vinyls: Vinyls | None
    error: str
    author_identity: str | None = None
    cacheable: bool = True
    body: dict = field(default_factory=dict)
    generation: dict | None = None

    @property
    def records(self) -> int:
        return len(self.vinyls.counts) if self.vinyls is not None else 0


def decode_vinyl(job: tuple[VinylKey, Path, dict | None]) -> DecodedVinyl:
    (carid, digest), path, generation = job
    identity = None
    body = {}
    try:
        if check_path(path).st_size > MAX_LIVERY_BYTES:
            return DecodedVinyl(None, "C_livery 文件过大", cacheable=False)
        with path.open("rb") as stream:
            raw = stream.read(MAX_LIVERY_BYTES + 1)
        if len(raw) > MAX_LIVERY_BYTES:
            return DecodedVinyl(None, "C_livery 文件过大", cacheable=False)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise OSError("读取期间 C_livery 已变化")
        payload = read_livery_payload(raw, carid)
        identity = payload.author_identity
        body = payload.metadata()
        # Reuse the mandatory similarity pass, including in process-pool workers.
        if generation is None:
            vinyls, generation = payload.analyze(fingerprints=True)
        else:
            vinyls = payload.read_vinyls()
        body.update(vinyls.statistics())
        return DecodedVinyl(vinyls, "", identity, body=body, generation=generation)
    except ValueError as error:
        return DecodedVinyl(None, str(error), identity, body=body)
    except OSError as error:
        return DecodedVinyl(None, str(error), cacheable=False)


class VinylCache:
    """Reuse parsed fingerprints by verified content digest for this review session."""

    def __init__(self, executor: ProcessPoolExecutor | None = None):
        self.executor = executor
        self.entries: OrderedDict[AnalysisKey, DecodedVinyl] = OrderedDict()
        # Retain small verdicts beyond eviction of the much larger similarity fingerprints.
        self.generation: OrderedDict[AnalysisKey, dict] = OrderedDict()
        self.records = 0

    def read(self, jobs: dict[VinylKey, Path]) -> dict[VinylKey, DecodedVinyl]:
        version = livery_generation.version()
        results = {}
        missing = []
        for key, path in jobs.items():
            cache_key = (key, version)
            if cache_key in self.entries:
                results[key] = self.entries[cache_key]
                self.entries.move_to_end(cache_key)
            else:
                missing.append((key, path, self.generation.get(cache_key)))
        if self.executor is not None and len(missing) >= PARALLEL_DECODE_MINIMUM:
            try:
                decoded = list(self.executor.map(decode_vinyl, missing, chunksize=2))
            except (BrokenProcessPool, OSError):
                self.executor = None
                decoded = map(decode_vinyl, missing)
        else:
            decoded = map(decode_vinyl, missing)
        for (key, _, _), result in zip(missing, decoded, strict=True):
            results[key] = result
            if result.cacheable:
                self.entries[key, version] = result
                self.records += result.records
                if result.generation:
                    self.generation[key, version] = result.generation
                    self.generation.move_to_end((key, version))
                    if len(self.generation) > 2048:
                        self.generation.popitem(last=False)
        while len(self.entries) > VINYL_CACHE_ENTRIES or self.records > VINYL_CACHE_RECORDS:
            _, evicted = self.entries.popitem(last=False)
            self.records -= evicted.records
        return results


def read_livery_files(directory: Path, target_name: str, image_route: str) -> dict:
    digests = {}
    errors = {}
    try:
        check_path(directory, directory=True)
    except (OSError, ValueError) as error:
        errors = dict.fromkeys(REQUIRED_FILES, f"{directory}：{error}")
    else:
        for name in REQUIRED_FILES:
            try:
                digests[name] = digest_file(directory / name)
            except (OSError, ValueError) as error:
                errors[name] = f"{directory / name}：{error}"

    metadata = {
        "name": "", "author": None, "header_author_identity": None, "metadata_error": errors.get("header", ""),
        "header_carid": None,
    }
    if "header" not in errors:
        try:
            raw = read_header(directory / "header")
            if hashlib.sha256(raw).hexdigest() != digests["header"]:
                digests.pop("header")
                errors["header"] = f"{directory / 'header'}：文件在读取时发生变化。"
                raise ValueError("读取期间 header 已变化")
            metadata = header_metadata(raw)
        except (OSError, ValueError) as error:
            metadata["metadata_error"] = str(error)

    match = UNIT_PATTERN.fullmatch(target_name)
    if all(part in digests for part in AUTHOR_FILES):
        try:
            metadata["pair_bytes"] = sum(check_path(directory / part).st_size for part in AUTHOR_FILES)
        except (OSError, ValueError):
            pass
    return {
        **metadata, "target_name": target_name,
        "timestamp": match[1].rsplit("_", 1)[-1],
        "sha256": digests, "unavailable_files": list(errors), "file_errors": errors,
        "thumbnail": f"{image_route}?v={digests['bigThumb.webp']}" if "bigThumb.webp" in digests else None,
    }


def describe_liveries(locations: list[LiveryLocation], vinyl_cache: VinylCache) -> list[tuple[dict, Vinyls | None]]:
    cards = []
    jobs = {}
    for directory, name, route in locations:
        card = read_livery_files(directory, name, route)
        digest = card["sha256"].get("C_livery")
        key = (int(UNIT_PATTERN.fullmatch(name)[2]), digest) if digest is not None else None
        if key is not None:
            jobs.setdefault(key, directory / "C_livery")
        cards.append((card, key))

    decoded = vinyl_cache.read(jobs)
    descriptions = []
    for card, key in cards:
        part = decoded[key] if key is not None else DecodedVinyl(None, card["file_errors"]["C_livery"])
        card.update(
            body_author_identity=part.author_identity, vinyl_error=part.error,
            body=part.body,
            generation=part.generation or livery_generation.unavailable(part.error),
            diagnostics=author_diagnostics(card["author"], card["header_author_identity"], part.author_identity),
            vinyl_layers=part.vinyls.total if part.vinyls is not None else None,
        )
        descriptions.append((card, part.vinyls))
    return descriptions


def differences(left: dict, right: dict) -> dict:
    same, different, unknown = [], [], []
    for name in REQUIRED_FILES:
        if name not in left["sha256"] or name not in right["sha256"]:
            unknown.append(name)
        elif left["sha256"][name] != right["sha256"][name]:
            different.append(name)
        else:
            same.append(name)
    name = author_key(left["author"])
    same_author = name is not None and name == author_key(right["author"])
    identity_differs = same_author and any(
        left[field] is not None and right[field] is not None and left[field] != right[field]
        for field in ("header_author_identity", "body_author_identity")
    )
    return {
        "same_files": same, "different_files": different, "unavailable_files": unknown,
        "same_author": same_author, "author_identity_differs": identity_differs,
    }


def reverse_similarity(score: dict | None) -> dict | None:
    if score is None:
        return None
    return {**score, "candidate_layers": score["comparison_layers"], "comparison_layers": score["candidate_layers"]}


@dataclass
class SaveComparisonIndex:
    occupied: dict[str, Path]
    error: str | None = None
    by_car: dict[str, list[tuple[dict, Vinyls | None]]] = field(default_factory=dict)
    positions: dict[str, tuple[int, int]] = field(default_factory=dict)


def removal_metadata(card: dict, expected: dict) -> dict:
    metadata = {}
    if "header" in expected and card["sha256"].get("header") == expected["header"]:
        metadata.update({key: card[key] for key in ("name", "author", "header_author_identity", "metadata_error")})
    if "C_livery" in expected and card["sha256"].get("C_livery") == expected["C_livery"]:
        metadata["body_author_identity"] = card["body_author_identity"]
    return metadata


def source_path(root: Path, relative: str, *, directory: bool = False) -> Path:
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("原始来源路径超出其所在目录。")
    check_path(path, directory=directory)
    return path


def group_batch_candidates(items: list[dict], threshold: int = DEFAULT_SIMILARITY_THRESHOLD) -> list[dict]:
    by_car = defaultdict(list)
    for item in items:
        by_car[item["carid"]].append(item)
    sections = []
    for carid, car_items in sorted(by_car.items()):
        by_name = defaultdict(list)
        for item in car_items:
            by_name[item["target_name"].casefold()].append(item["id"])
        conflicts = [ids for ids in by_name.values() if len(ids) > 1]
        reserved = {candidate_id for group in conflicts for candidate_id in group}
        remaining = {item["id"] for item in car_items} - reserved
        scores = {
            (item["id"], other["candidate_id"]): other["vinyl_similarity"]["score"]
            for item in car_items if item["id"] in remaining
            for other in item["comparisons"]
            if other["candidate_id"] in remaining and other["vinyl_similarity"] is not None
        }
        clusters = {candidate_id: {candidate_id} for candidate_id in sorted(remaining)}
        edges = sorted(
            (-score, left, right) for (left, right), score in scores.items()
            if left < right and score >= threshold
        )
        for _, left, right in edges:
            first, second = clusters[left], clusters[right]
            if first is second or any(
                scores.get((a, b), -1) < threshold for a in first for b in second
            ):
                continue
            merged = first | second
            for candidate_id in merged:
                clusters[candidate_id] = merged
        similar = [sorted(group) for key, group in clusters.items() if len(group) > 1 and key == min(group)]
        sections.append({
            "carid": carid, "conflicts": conflicts, "similar": similar,
            "other": [key for key, group in clusters.items() if len(group) == 1],
        })
    return sections


class ReviewBatch:
    def __init__(
        self, manifest_path: Path, executor: ProcessPoolExecutor | None = None, *, cars_json: Path | None = None,
        backup_root: Path | None = None, settings_store: SettingsStore | None = None,
    ):
        if manifest_path.name != "manifest.json":
            raise ValueError("请选择批次的 manifest.json。")
        self.batch = manifest_path.parent.resolve(strict=True)
        self.manifest_path = self.batch / manifest_path.name
        self.report_path = self.batch / "review.json"
        self.vinyl_cache = VinylCache(executor)
        self.similarities: OrderedDict[tuple[str, str, str], dict | None] = OrderedDict()
        self.author_edits = StagedAuthorEdits(self.batch)
        self.settings_store = settings_store if settings_store is not None else SettingsStore()
        settings = self.settings_store.load().settings
        self.car_names = read_car_names(cars_json if cars_json is not None else settings.cars_json,
                                        settings.cars_cdn_url)
        dedupe_path = self.batch / "dedupe.json"
        check_path(dedupe_path)
        dedupe_data = dedupe_path.read_bytes()
        dedupe = json.loads(dedupe_data)
        if not isinstance(dedupe, dict) or dedupe.get("cleanup_complete") is not True:
            raise ValueError("请先完成本批次的精确查重。")
        location, self.save_root = dedupe_location(dedupe)
        if self.save_root.exists(follow_symlinks=False):
            check_path(self.save_root, directory=True)
        with locked_manifest(self.manifest_path) as manifest_data:
            manifest = json.loads(manifest_data)
            candidates = load_candidates(manifest, self.batch)
        manifest_digest = hashlib.sha256(manifest_data).hexdigest()
        self.location_scope = hashlib.sha256(f"{self.manifest_path}\0{manifest_digest}".encode()).hexdigest()
        validate_dedupe(dedupe, {"manifest_sha256": manifest_digest, "batch_id": self.batch.name, "schema_version": 1},
                        candidates)
        if "backed_up_save" in manifest and dedupe_location(manifest["backed_up_save"]) != (location, self.save_root):
            raise ValueError("查重报告与本批次全量备份绑定的存档不匹配。")

        self.source_root = manifest["source_root"]
        self.scan = scan_summary(manifest)
        limits = manifest.get("unpack_limits")
        try:
            self.unpack_limits = DEFAULT_UNPACK_LIMITS if limits is None else UnpackLimits(**limits)
        except TypeError as error:
            raise ValueError("批次记录的解包限制无效。") from error
        source_root = Path(self.source_root).resolve()
        self.similarity_threshold = manifest.get("similarity_threshold", DEFAULT_SIMILARITY_THRESHOLD)
        if type(self.similarity_threshold) is not int or not 0 <= self.similarity_threshold <= 100:
            raise ValueError("批次记录的同车型相似度无效。")
        backup_required = dedupe.get("backup_required") is True
        recorded_root = manifest.get("backup_root")
        journal_path = self.batch / "import.json"
        if recorded_root is None:
            if journal_path.exists(follow_symlinks=False):
                check_path(journal_path)
                recorded_root = json.loads(journal_path.read_bytes()).get("backup_root")
        if recorded_root is not None:
            backup_root = Path(recorded_root)
            if not backup_root.is_absolute() or backup_root.resolve() != backup_root:
                raise ValueError("批次记录的备份根目录无效。")
        elif backup_root is None:
            backup_root = DEFAULT_BACKUP_ROOT if backup_required or journal_path.exists() else settings.backup_root
        validate_paths(download=source_root, staging=self.batch, backup=backup_root, save=location.account)
        self.identity = {
            "schema_version": 1, "batch_id": self.batch.name, "manifest_sha256": manifest_digest,
            "dedupe_sha256": hashlib.sha256(dedupe_data).hexdigest(), "save_root": str(self.save_root),
        }
        self.candidates = {
            entry["id"]: candidates[entry["id"]] for entry in dedupe["candidates"]
            if entry["status"] in RETAINED
        }
        self.sources = {candidate_id: [entry] for candidate_id, entry in self.candidates.items()}
        for entry in dedupe["candidates"]:
            if entry["status"] == "duplicate_in_batch":
                self.sources[entry["retained_candidate_id"]].append(candidates[entry["id"]])
        self.carids = {entry["carid"] for entry in self.candidates.values()}
        self.importer = SaveImporter(
            self.batch, self.save_root, self.identity, backup_root, location, backup_required=backup_required,
        )
        self.restorer = SaveRestorer(self.importer, self.author_edits)

    def load_decisions(self) -> tuple[dict, str, set[str]]:
        if not self.report_path.exists(follow_symlinks=False):
            return {}, "batch", set()
        check_path(self.report_path)
        report = json.loads(self.report_path.read_bytes())
        if any(report.get(key) != value for key, value in self.identity.items()):
            raise ValueError("审核记录与本批次或存档不匹配。")
        decisions = report["decisions"]
        if any(candidate_id not in self.candidates
               or decision.get("action") not in SAVED_ACTIONS
               for candidate_id, decision in decisions.items()):
            raise ValueError("审核记录包含无效的候选编号或决定。")
        phase = report.get("phase", "batch")
        if phase not in {"batch", "save", "metadata", "import"}:
            raise ValueError("审核记录包含无效的阶段。")
        return decisions, phase, {item["id"] for item in report.get("pending_import", [])}

    def save_decisions(self, report: dict, *, durable: bool = False) -> None:
        write_report(self.report_path, {
            **self.identity, "phase": report["phase"], "decisions": report["decisions"],
            "pending_import": [{"id": item["id"]} for item in report["pending_import"]],
        }, durable=durable)

    def deletion_files(self, entry: dict, approved: dict | None = None) -> tuple[Path, list[Path], dict]:
        directory = self.batch / entry["staged_path"]
        parent = directory.parent
        if not parent.exists(follow_symlinks=False):
            return directory, [], {}
        check_path(parent, directory=True)
        if any(path.name != directory.name for path in parent.iterdir()):
            raise ValueError(f"暂存候选目录内有额外项目：{parent}")
        if not directory.exists(follow_symlinks=False):
            return directory, [], {}
        check_path(directory, directory=True)
        files = sorted(directory.iterdir())
        actual = {}
        for path in files:
            if path.name not in REQUIRED_FILES:
                raise ValueError(f"暂存文件已变更，无法删除：{path}")
            actual[path.name] = digest_file(path)
        if approved is not None:
            if any(digest != approved.get(name) for name, digest in actual.items()):
                raise ValueError(f"暂存文件已变更，无法删除：{directory}")
        else:
            expected = entry["sha256"]
            if "bigThumb.webp" in actual and actual["bigThumb.webp"] != expected["bigThumb.webp"]:
                raise ValueError(f"暂存缩略图已变更，无法删除：{directory}")
            if any(name in actual and actual[name] != expected[name] for name in AUTHOR_FILES):
                self.author_edits.read_edit(entry, {**expected, **actual})
        return directory, files, actual

    def recover_removal_metadata(self, candidate_id: str, budget: UnpackBudget | None = None) -> dict:
        entry = self.candidates[candidate_id]
        staged = self.batch / entry["staged_path"]
        metadata = {}
        try:
            check_path(staged.parent, directory=True)
            (card, _), = describe_liveries([(staged, entry["target_name"], "")], self.vinyl_cache)
            metadata = removal_metadata(card, entry["sha256"])
        except (OSError, ValueError):
            pass
        if "name" in metadata and "body_author_identity" in metadata:
            return metadata

        if budget is None:
            budget = UnpackBudget(self.unpack_limits)
        for source in self.sources[candidate_id]:
            try:
                with tempfile.TemporaryDirectory(prefix="review-metadata-") as folder:
                    root = Path(self.source_root).resolve(strict=True)
                    archives = [source["source_archive"], *source["nested_archives"]] if source["source_archive"] else []
                    if len(archives) > self.unpack_limits.max_depth:
                        continue
                    for index, relative in enumerate(archives):
                        archive = source_path(root, relative)
                        root = Path(folder).resolve() / str(index)
                        root.mkdir()
                        extract_archive(archive, root, budget)
                    original = source_path(root, source["directory_path"], directory=True)
                    (card, _), = describe_liveries([(original, entry["target_name"], "")], self.vinyl_cache)
                    metadata.update(removal_metadata(card, entry["sha256"]))
                    if "name" in metadata and "body_author_identity" in metadata:
                        break
            except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile):
                continue
        return metadata

    def finish_removals(self, decisions: dict) -> None:
        for candidate_id, decision in decisions.items():
            if decision["action"] != "remove" or decision.get("removal_complete"):
                continue
            directory, files, _ = self.deletion_files(self.candidates[candidate_id], decision.get("removed_sha256"))
            for path in files:
                path.unlink()
            if directory.exists(follow_symlinks=False):
                directory.rmdir()
            if directory.parent.exists(follow_symlinks=False):
                directory.parent.rmdir()
            decision["removal_complete"] = True

    def staged_cards(self, decisions: dict, journal: dict, candidate_ids=None) -> dict:
        staged_locations = {}
        failed = {}
        for candidate_id in self.candidates if candidate_ids is None else candidate_ids:
            if (journal["entries"].get(candidate_id, {}).get("status") in {"committed", "reverted"}
                    or decisions.get(candidate_id, {}).get("action") == "remove"):
                continue
            entry = self.candidates[candidate_id]
            staged = self.batch / entry["staged_path"]
            try:
                check_path(staged.parent, directory=True)
            except (OSError, ValueError) as error:
                failed[candidate_id] = f"{staged.parent}：{error}"
                continue
            staged_locations[candidate_id] = (staged, entry["target_name"], f"thumb/batch/{candidate_id}")
        descriptions = describe_liveries(list(staged_locations.values()), self.vinyl_cache)
        return {**failed, **dict(zip(staged_locations, descriptions, strict=True))}

    def vinyl_similarity(self, carid: str, left: dict, right: dict, lhs: Vinyls | None, rhs: Vinyls | None) -> dict | None:
        if lhs is None or rhs is None:
            return None
        first, second = left["sha256"]["C_livery"], right["sha256"]["C_livery"]
        reverse = second < first
        key = (carid, second, first) if reverse else (carid, first, second)
        if key in self.similarities:
            self.similarities.move_to_end(key)
        else:
            self.similarities[key] = compare_vinyls(rhs, lhs) if reverse else compare_vinyls(lhs, rhs)
            if len(self.similarities) > SIMILARITY_CACHE_PAIRS:
                self.similarities.popitem(last=False)
        score = self.similarities[key]
        if score is None:
            return None
        return reverse_similarity(score) if reverse else score.copy()

    def build_report(
        self, decisions: dict, phase: str, journal: dict, staged_cards: dict,
        save_index: SaveComparisonIndex | None, *, compare_batch: bool = True,
    ) -> dict:
        items, batch_by_car = {}, defaultdict(list)
        batch_vinyls = {}
        active_by_name = defaultdict(list)
        for candidate_id, entry in self.candidates.items():
            decision = decisions.get(candidate_id, {})
            action = decision.get("action")
            item = {
                **entry, "sources": self.sources[candidate_id], "action": action,
                "car_name": self.car_names.get(int(entry["carid"])),
                "save_conflict": None, "batch_conflicts": [], "comparisons": [],
            }
            items[candidate_id] = item
            commit = journal["entries"].get(candidate_id)
            if commit and commit["status"] in {"committed", "reverted"}:
                item["status"] = "imported" if commit["status"] == "committed" else "reverted"
                item["card"] = {"name": commit.get("name"), "target_name": entry["target_name"], "thumbnail": None}
                continue
            if action == "remove":
                item["status"] = "removed"
                item["card"] = {
                    **decision.get("removed_card", {}),
                    "target_name": entry.get("original_name") or entry["target_name"],
                    "thumbnail": None,
                }
                continue
            if isinstance(staged_cards.get(candidate_id), str) or candidate_id not in staged_cards:
                item["reason"] = staged_cards.get(candidate_id) or f"没有找到暂存目录：{self.batch / entry['staged_path']}"
                item["status"] = "invalid_stage"
                continue
            card, vinyls = staged_cards[candidate_id]
            item["card"] = card
            expected = item["sha256"]
            actual = card["sha256"]
            if actual.keys() != expected.keys() or actual["bigThumb.webp"] != expected["bigThumb.webp"]:
                problems = list(dict.fromkeys(card["file_errors"].values()))
                if "bigThumb.webp" in actual and actual["bigThumb.webp"] != expected["bigThumb.webp"]:
                    problems.append(f"{self.batch / entry['staged_path'] / 'bigThumb.webp'}：文件内容与批次清单不一致。")
                item["reason"] = "\n".join(problems) or "暂存文件列表与批次清单不一致。"
                item["status"] = "invalid_stage"
                continue
            if actual != expected:
                try:
                    item["author_edit"] = self.author_edits.read_edit(item, actual)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    item["reason"] = f"{self.batch / entry['staged_path']}：作者修改记录校验失败。{error}"
                    item["status"] = "invalid_stage"
                    continue
            card["preview"] = {"file": str(self.batch / entry["staged_path"] / "C_livery"),
                               "body_sha256": actual["C_livery"]}
            item["status"] = "skipped" if item["action"] in EXCLUDED_ACTIONS else "retained"
            batch_by_car[item["carid"]].append(item)
            batch_vinyls[candidate_id] = vinyls
            if item["status"] == "retained":
                active_by_name[item["target_name"].casefold()].append(candidate_id)

        conflicts = [ids for ids in active_by_name.values() if len(ids) > 1]
        for ids in conflicts:
            for candidate_id in ids:
                items[candidate_id]["batch_conflicts"] = [other for other in ids if other != candidate_id]

        if phase == "batch" and compare_batch:
            for carid, peers in batch_by_car.items():
                for item, other in combinations(peers, 2):
                    left, right = item["id"], other["id"]
                    score = self.vinyl_similarity(carid, item["card"], other["card"],
                                                  batch_vinyls[left], batch_vinyls[right])
                    common = {
                        "kind": "batch",
                        "directory_conflict": item["target_name"].casefold() == other["target_name"].casefold(),
                        **differences(item["card"], other["card"]),
                    }
                    item["comparisons"].append({
                        **common, "candidate_id": right, "card": other["card"], "vinyl_similarity": score,
                    })
                    other["comparisons"].append({
                        **common, "candidate_id": left, "card": item["card"], "vinyl_similarity": reverse_similarity(score),
                    })
        elif phase != "batch":
            self.compare_with_save(items, batch_vinyls, save_index)

        queue, old_versions = [], []
        for item in items.values():
            if item["status"] != "pending_import":
                continue
            candidate_id = item["id"]
            queued = {**self.candidates[candidate_id], "sha256": item["card"]["sha256"], "sources": item["sources"]}
            if "author_edit" in item:
                queued["author_edit"] = item["author_edit"]
            decision = decisions.get(candidate_id, {})
            if name := decision.get("old_directory"):
                expected = decision.get("old_sha256")
                actual = next((other["card"]["sha256"] for other in item["comparisons"]
                               if other["kind"] == "save" and other["card"]["target_name"] == name), None)
                if error := old_version_problem(name, expected, actual):
                    item["old_version_error"] = f"{name}：{error}请重新选择或清除标记。"
                else:
                    old_versions.append({"candidate_id": candidate_id, "save_directory": name})
                queued.update(old_directory=name, old_sha256=expected)
            queue.append(queued)
        old_versions.extend(
            {"candidate_id": imported["id"], "save_directory": imported["old_directory"]}
            for imported in journal["entries"].values()
            if imported["status"] == "committed" and imported.get("old_directory")
        )
        return {
            **self.identity, "save_path": str(self.importer.save_path), "source_root": self.source_root,
            "decisions": decisions,
            "phase": phase, "candidates": list(items.values()), "pending_import": queue, "old_versions": old_versions,
            "batch_conflicts": conflicts,
            "batch_groups": (group_batch_candidates(list(items.values()), self.similarity_threshold)
                             if phase == "batch" and compare_batch else []),
            "similarity_threshold": self.similarity_threshold,
        }

    def index_comparison_save(self) -> SaveComparisonIndex:
        try:
            save_root = self.importer.active_save_root()
            return SaveComparisonIndex({path.name.casefold(): path for path in save_root.iterdir()},
                                       positions=read_game_layout(save_root)[1])
        except (OSError, ImportBlocked) as error:
            return SaveComparisonIndex({}, error=f"{self.importer.save_path}：{error}")

    def compare_with_save(self, items: dict, batch_vinyls: dict, index: SaveComparisonIndex | None) -> None:
        if index is None or index.error:
            for item in items.values():
                if item["status"] == "retained":
                    item["status"] = "unavailable_save"
                    item["reason"] = index.error if index else "没有可用于对照的存档目录索引。"
            return
        active = [item for item in items.values() if item["status"] == "retained"]
        new_carids = {item["carid"] for item in active} - index.by_car.keys()
        if new_carids:
            index.by_car.update((carid, []) for carid in new_carids)
            save_locations = []
            location_carids = []
            for path in index.occupied.values():
                match = UNIT_PATTERN.fullmatch(path.name)
                if match and match[2] in new_carids:
                    save_locations.append((path, path.name, f"thumb/save/{path.name}"))
                    location_carids.append(match[2])
            for carid, description in zip(
                location_carids, describe_liveries(save_locations, self.vinyl_cache), strict=True,
            ):
                saved, _ = description
                saved["position"] = index.positions.get(saved["target_name"])
                index.by_car[carid].append(description)
        for item in active:
            target = item["target_name"].casefold()
            occupied_path = index.occupied.get(target)
            if occupied_path is not None:
                item["save_conflict"] = occupied_path.name
            for saved, vinyls in index.by_car[item["carid"]]:
                item["comparisons"].append({
                    "kind": "save", "card": saved, "directory_conflict": saved["target_name"].casefold() == target,
                    "vinyl_similarity": self.vinyl_similarity(item["carid"], item["card"], saved,
                                                              batch_vinyls[item["id"]], vinyls),
                    **differences(item["card"], saved),
                })
            if item["save_conflict"]:
                item["status"] = "blocked_save"
            elif item["batch_conflicts"]:
                item["status"] = "blocked_batch"
            elif item["action"] == "approve" or not item["comparisons"]:
                item["status"] = "pending_import"
            else:
                item["status"] = "review"

    def update(self, choice: dict | None = None, *, history_only: bool = False) -> dict:
        with (cache_guard(self.batch, self.importer.backup, self.importer.account_backup),
              locked_manifest(self.manifest_path) as manifest_data):
            if hashlib.sha256(manifest_data).hexdigest() != self.identity["manifest_sha256"]:
                raise ValueError("解包清单已变化。")
            check_path(self.batch / "candidates", directory=True)
            decisions, phase, previous_queue = self.load_decisions()
            previous_decisions, previous_phase = deepcopy(decisions), phase
            journal = self.importer.load()
            if history_only:
                if choice is not None and choice.get("action") not in RESTORE_ACTIONS:
                    raise ReviewConflict("请返回审核页处理导入决定。")
                if not journal["entries"] and self.importer.pending_restore_path() is None:
                    raise ReviewConflict("本批次暂无导入或待恢复记录。")
            self.importer.reconcile(journal)
            self.restorer.apply_history(journal)
            recovered_author = self.author_edits.recover(self.candidates)
            recovery_budget = UnpackBudget(self.unpack_limits)
            for candidate_id, decision in decisions.items():
                if decision["action"] == "remove" and "removed_card" not in decision:
                    metadata = self.recover_removal_metadata(candidate_id, recovery_budget)
                    if metadata:
                        decision["removed_card"] = metadata
            self.finish_removals(decisions)
            action = choice.get("action") if choice is not None else None
            staged_cards = self.staged_cards(decisions, journal)
            save_index = self.index_comparison_save() if phase != "batch" else None
            report = self.build_report(
                decisions, phase, journal, staged_cards, save_index,
                compare_batch=choice is None or (history_only and action == "preview_restore"),
            )
            rebuild, save_changed = False, False
            author_index = None
            restore_preview = None
            operation_changes = None
            message, import_error = None, False
            new_conflicts = [item["save_conflict"] for item in report["candidates"]
                             if item["id"] in previous_queue and item["status"] == "blocked_save"]
            stale_marks = [item["old_version_error"] for item in report["candidates"] if "old_version_error" in item]
            if (
                not history_only and phase in {"metadata", "import"} and (new_conflicts or stale_marks)
                and (not isinstance(action, str) or action not in RESTORE_ACTIONS)
            ):
                phase = "save"
                message = (f"存档新增同名目录，已返回存档审核：{'、'.join(new_conflicts)}" if new_conflicts
                           else f"待删除的旧版需要重新核对，已返回存档审核。{stale_marks[0]}")
                import_error = True
            elif choice is not None:
                if action == "complete_batch":
                    if phase != "batch":
                        raise ReviewConflict("同批审核已完成。")
                    if report["batch_conflicts"]:
                        raise ReviewConflict("请先处理仍待保留的同名目录冲突。")
                    phase = "save"
                elif action == "reopen_batch":
                    if phase != "save":
                        raise ReviewConflict("当前正在进行同批审核。")
                    phase = "batch"
                elif action == "open_metadata":
                    if phase != "save":
                        raise ReviewConflict("请先完成同批审核并进入存档审核。")
                    if stale_marks:
                        raise ReviewConflict(stale_marks[0])
                    phase = "metadata"
                elif action == "reopen_save":
                    if phase != "metadata":
                        raise ReviewConflict("当前未处于元数据预览。")
                    phase = "save"
                elif action == "open_import":
                    if phase != "metadata":
                        raise ReviewConflict("请先打开元数据预览。")
                    phase = "import"
                elif action == "reopen_metadata":
                    if phase != "import":
                        raise ReviewConflict("当前未处于导入与恢复步骤。")
                    phase = "metadata"
                elif action == "commit_import":
                    if phase != "import" or choice.get("confirmed") is not True:
                        raise ReviewConflict("请先打开导入与恢复并确认写入。")
                    phase, message, import_error = self.commit_import(report, journal, choice.get("plan_token"))
                    changes = [
                        {"path": f"{entry['target_name']}/{name}", "change": "added"}
                        for item in report["pending_import"]
                        if (entry := journal["entries"].get(item["id"])) and entry["status"] == "committed"
                        for name in sorted(entry["sha256"])
                    ]
                    if changes:
                        operation_changes = {"target": str(self.importer.save_root), "changes": changes}
                    rebuild = save_changed = True
                elif isinstance(action, str) and action in RESTORE_ACTIONS:
                    if not history_only and phase != "import":
                        raise ReviewConflict("请先打开导入与恢复。")
                    try:
                        restore_preview, message, operation_changes = self.restore_action(choice, journal)
                    except (OSError, ValueError, KeyError) as failure:
                        message, import_error = str(failure), True
                    rebuild = save_changed = action != "preview_restore"
                elif action in ("edit_author", "restore_author"):
                    if phase != "metadata":
                        raise ReviewConflict("请先打开元数据预览。")
                    author_index = save_authors(self.importer.active_save_root())
                    self.apply_author_choice(report, choice, author_index[0])
                    candidate_id = choice["candidate_id"]
                    staged_cards.pop(candidate_id, None)
                    staged_cards.update(self.staged_cards(decisions, journal, (candidate_id,)))
                    rebuild = True
                else:
                    if phase in {"metadata", "import"}:
                        raise ReviewConflict("请返回存档审核调整导入决定。")
                    self.apply_choice(report, choice)
                    rebuild = True
            if phase != "batch" and (save_changed or previous_phase == "batch"):
                save_index = self.index_comparison_save()
            if rebuild or (phase == "batch") != (previous_phase == "batch"):
                report = self.build_report(decisions, phase, journal, staged_cards, save_index)
            else:
                report["phase"] = phase
            if rebuild and action == "remove":
                # Record the intent before deleting any file so a restart can finish the removal.
                self.save_decisions(report, durable=True)
                self.finish_removals(decisions)
            if phase == "metadata" and not history_only:
                if author_index is None:
                    save_root = self.importer.save_path
                    try:
                        save_root = self.importer.active_save_root()
                        author_index = save_authors(save_root)
                    except (OSError, ValueError) as error:
                        author_index = [], [{"path": str(save_root), "reason": f"无法打开存档目录：{error}"}]
                report["metadata"] = self.metadata_preview(report, *author_index)
            manifest = self.importer.backup_manifest(journal)
            backup_exists = manifest is not None and manifest.is_file(follow_symlinks=False)
            report["backup_manifest"] = str(manifest) if backup_exists else None
            if phase == "import" or history_only:
                blocked = None
                try:
                    self.importer.check_idle()
                except (OSError, ValueError) as error:
                    blocked = str(error)
                restore = self.restorer.status()
                restore["blocked"] = None
                try:
                    self.importer.check_write()
                except (OSError, ValueError) as error:
                    restore["blocked"] = str(error)
                if manifest and not backup_exists:
                    blocked = blocked or "找不到本批关联的全量备份。"
                report["import"] = {
                    "entries": list(journal["entries"].values()), "backup_manifest": str(manifest) if manifest else None,
                    "account_root": str(self.importer.account),
                    "blocked": "存档还有未完成的恢复。" if restore["pending"] else blocked,
                    "backup_exists": backup_exists, "legacy_backup": manifest == self.importer.account_backup / "manifest.json",
                    "plan_token": plan_token(report["pending_import"]), "restore": restore,
                }
            committed = [record for record in journal["entries"].values() if record["status"] == "committed"]
            if committed and (phase in {"save", "import"} or history_only):
                report["game_locations"] = self.game_locations(committed)
            queued_ids = {item["id"] for item in report["pending_import"]}
            if recovered_author or phase != previous_phase or decisions != previous_decisions or queued_ids != previous_queue:
                self.save_decisions(report)
            if history_only:
                report.update(phase="import", history_only=True, pending_import=[])
            if restore_preview is not None:
                report["restore_preview"] = restore_preview
            if message:
                report["import_notice"] = {"text": message, "error": import_error}
                if operation_changes is not None:
                    report["import_notice"]["file_changes"] = operation_changes
            report["scan"] = self.scan
            return report

    def restore_action(self, choice: dict, journal: dict) -> tuple[dict | None, str | None, dict | None]:
        operation = choice["action"]
        action = choice.get("restore_kind")
        candidate_id = choice.get("candidate_id")
        if not isinstance(action, (str, type(None))) or not isinstance(candidate_id, (str, type(None))):
            raise ValueError("无效的存档恢复操作。")
        entry = journal["entries"].get(candidate_id)
        candidate = self.candidates.get(candidate_id)
        if operation == "preview_restore":
            return self.restorer.preview(action, journal, entry, candidate), None, None
        if choice.get("confirmed") is not True:
            raise ValueError("请核对影响范围并确认恢复操作。")
        if operation == "cancel_restore":
            self.restorer.cancel()
            return None, "已撤回未完成的恢复。", None
        if operation == "resume_restore":
            event = self.restorer.resume()
        else:
            event = self.restorer.start(action, choice.get("token"), journal, entry, candidate)
        journal.update(self.importer.load())
        self.restorer.apply_history(journal)
        messages = {"full": "已恢复到所选全量备份。", "remove": "已撤销所选涂装的新增。",
                    "author": "已还原所选涂装的原始作者。"}
        details = {"target": event["target"], "changes": event["changes"]} if "changes" in event else None
        return None, messages[event["action"]], details

    def commit_import(self, report: dict, journal: dict, token: str | None) -> tuple[str, str, bool]:
        try:
            self.importer.check_idle()
        except (OSError, ValueError) as error:
            return "import", str(error), True
        queue = report["pending_import"]
        if plan_token(queue) != token:
            return "import", "待导入清单已变化，请核对后重新确认。", True
        if not queue:
            return "import", "当前批次没有待导入的涂装。", False
        cards = {item["id"]: item["card"] for item in report["candidates"] if "card" in item}
        import_record = self.importer.load()
        error = conflict = None
        try:
            conflict = self.importer.commit(import_record, [
                {**item, "name": cards[item["id"]]["name"], "author": cards[item["id"]]["author"]}
                for item in queue
            ])
        except (OSError, ValueError, KeyError) as failure:
            error = failure
        self.restorer.apply_history(import_record)
        journal.update(import_record)
        count = sum(journal["entries"].get(item["id"], {}).get("status") == "committed" for item in queue)
        message = f"本次已导入 {count} 份涂装。"
        if conflict:
            return "save", f"{message} 存档新增同名目录，已返回存档审核：{conflict['target_name']}", True
        if isinstance(error, OldVersionChanged):
            return "save", f"{message} {error}请重新选择或清除标记。", True
        if error is not None:
            return "import", f"{message} {error}", True
        return "import", message, False

    def game_locations(self, committed: list[dict], *, known_revision: str = "") -> dict:
        try:
            completed = read_location_completions(self.location_scope)
        except (OSError, ValueError, TypeError):
            completed = {}
        try:
            save_root, revision = self.importer.read_layout_snapshot()
            try:
                running = game_running()
            except OSError:
                running = None
            try:
                calibration_ready = read_calibration(records_path())[2].ready
            except (OSError, KeyError, TypeError, ValueError):
                calibration_ready = False
            settings = self.settings_store.load().settings
            controls = {
                "game_running": running, "calibration_ready": calibration_ready,
                "simulated_navigation": settings.simulated_navigation,
                "key_hold_ms": settings.key_hold_ms, "key_gap_ms": settings.key_gap_ms,
            }
            if known_revision and known_revision == revision:
                return {"unchanged": True, "completed": completed, **controls}
            total, positions = read_game_layout(save_root)
            order = game_order_revision(save_root, positions)
            history = SaveAuthorTool(self.importer.location, self.importer.backup_root).history(self.importer)
            events = sorted((event for event in history["events"].values() if event["phase"] == "done"),
                            key=lambda event: event["completed_at"])
            imported = [self.location_card(save_root, record["target_name"], positions, events, record)
                        for record in committed]
            old_versions = {}
            for record in committed:
                if name := record.get("old_directory"):
                    card = self.location_card(save_root, name, positions, events, old_record=record)
                    old_versions.setdefault((name, card.get("error")), card)
            if self.importer.read_layout_snapshot() != (save_root, revision):
                raise ImportBlocked("读取期间存档已变化，请刷新位置。")
        except (OSError, ValueError) as error:
            return {"error": str(error)}
        old_cards = list(old_versions.values())
        for item in imported + old_cards:
            if position := item["position"]:
                item["key_path"] = shortest_key_path(position["row"], position["column"], total)
        return {
            "total_columns": total, "imported": imported, "old_versions": old_cards,
            "revision": revision, "order_revision": order, "completed": completed, **controls,
            "focus_wait_seconds": FOCUS_WAIT_SECONDS,
        }

    def locations_from_history(self, *, known_revision: str = "") -> dict:
        with cache_guard(self.batch), locked_manifest(self.manifest_path) as manifest_data:
            if hashlib.sha256(manifest_data).hexdigest() != self.identity["manifest_sha256"]:
                raise ReviewConflict("解包清单已变化。")
            journal = self.importer.load()
            self.restorer.apply_history(journal)
            committed = [record for record in journal["entries"].values() if record["status"] == "committed"]
            return self.game_locations(committed, known_revision=known_revision)

    def locate_in_game(self, choice: dict) -> dict:
        method = choice.get("method", "keys")
        if method == "complete":
            return overlay_command("complete", session=choice.get("session"), scope=self.location_scope)
        if method == "stop":
            return overlay_command("stop", session=choice.get("session"))
        if method not in ("keys", "wheel"):
            raise ValueError("无效的定位方式。")
        simulated = method == "keys"
        if simulated and not self.settings_store.load().settings.simulated_navigation:
            raise ReviewConflict("模拟按键定位已关闭，可使用滚轮定位。")
        name = choice.get("target_name")
        expected = (choice.get("row"), choice.get("column"), choice.get("total_columns"))
        group = choice.get("kind", "imported")
        candidate_id = choice.get("candidate_id")
        if (not isinstance(name, str) or not UNIT_PATTERN.fullmatch(name)
                or group not in ("imported", "old_versions")
                or ((not simulated or group == "old_versions") and not isinstance(candidate_id, str))
                or (simulated and any(type(value) is not int for value in expected))):
            raise ValueError("无效的定位请求。")

        locations = self.locations_from_history()
        if locations.get("error"):
            raise ReviewConflict(locations["error"])
        item = next((item for item in locations[group] if item["target_name"] == name
                     and (candidate_id is None or item["candidate_id"] == candidate_id)), None)
        refresh_hint = "请点击「刷新位置」重新读取存档，再回到「我的设计」首页。"
        if item is None or not item["position"] or item.get("error"):
            reason = item.get("error") if item is not None else None
            raise ReviewConflict((reason or "此涂装的位置已不可用。") + refresh_hint)
        position = item["position"]
        if simulated:
            if (position["row"], position["column"], locations["total_columns"]) != expected:
                raise ReviewConflict("存档中的游戏内位置已变化。" + refresh_hint)
            if not self.settings_store.load().settings.simulated_navigation:
                raise ReviewConflict("模拟按键定位已关闭。")
            if self.importer.read_layout_snapshot()[1] != locations["revision"]:
                raise ReviewConflict("存档中的游戏内位置已变化。" + refresh_hint)
            sent = send_game_keys(item["key_path"], hold_ms=locations["key_hold_ms"], gap_ms=locations["key_gap_ms"])
            return {"message": (f"已向游戏发送 {sent} 次方向键，请核对涂装。" if sent else
                                "目标就在 1 行 1 列，无需按键。")}
        if locations["game_running"] is None:
            raise ReviewConflict("无法确认 FH6 是否已启动，请检查游戏并刷新位置。")
        if not locations["game_running"]:
            raise ReviewConflict("请先启动 FH6，进入「我的设计」首页，再点击「定位」。")
        start = {"key": "first", "row": 1, "column": 1, "car_id": 0, "name": "首页"}
        target = {"key": name, **position, "car_id": int(item["carid"]), "name": item["name"] or name}
        result = start_overlay(self.importer.location, self.importer.backup_root, locations["revision"], start, target,
                               locations["total_columns"], from_first=True,
                               dynamic_compensation=self.settings_store.load().settings.dynamic_compensation,
                               completion={"scope": self.location_scope, "key": item["completion_key"]})
        result["message"] = f"请切回「我的设计」首页。{result['message']}"
        return result

    def location_card(self, save_root: Path, directory_name: str, positions: dict[str, tuple[int, int]], events: list,
                      record: dict | None = None, *, old_record: dict | None = None) -> dict:
        binding = record or old_record
        group = "old_versions" if old_record else "imported"
        match = UNIT_PATTERN.fullmatch(directory_name) if isinstance(directory_name, str) else None
        carid = match[2] if match else None
        card = {
            "target_name": directory_name, "name": record.get("name") if record else None,
            "carid": carid, "car_name": self.car_names.get(int(carid)) if carid else None,
            "thumbnail": None, "position": None,
            "candidate_id": binding["id"],
            "completion_key": f"{group}/{binding['id']}/{directory_name}/{binding['updated_at']}",
        }
        if match is None or directory_name not in positions:
            return {**card, "error": "当前存档中已找不到这个涂装目录。"}
        directory = save_root / directory_name
        try:
            info = check_path(directory, directory=True)
        except (OSError, ValueError) as error:
            return {**card, "error": f"无法读取涂装目录 {directory}：{error}"}
        expected = binding.get("old_sha256" if old_record else "sha256")
        actual, file_errors = {}, {}
        for name in REQUIRED_FILES:
            try:
                actual[name] = digest_file(directory / name)
            except FileNotFoundError:
                file_errors[name] = "文件缺失"
            except (OSError, ValueError) as error:
                file_errors[name] = str(error)
        updated, author_directory = expected, None
        for event in events:
            before = event["before_sha256"]
            if (updated and Path(event["target"]).name == directory_name
                    and all(updated.get(name) == digest for name, digest in before.items())):
                updated = {**updated, **event["after_sha256"]}
                author_directory = event["after_id"]
        author_changed = updated != expected and actual == updated
        if old_record:
            if problem := old_version_problem(directory_name, updated if author_changed else expected, actual):
                card["error"] = f"{problem}请在游戏中手动核对。"
                if not expected:
                    return card
        else:
            body = actual.get("C_livery")
            verified_body = body is not None and body in ((expected or {}).get("C_livery"),
                                                          (updated or {}).get("C_livery"))
            verified_directory = (not record.get("directory_id")
                                  or entry_id(info) in (record["directory_id"], author_directory)
                                  or save_root != self.save_root or record.get("restored_from_backup"))
            if not verified_body or not verified_directory:
                card["error"] = "当前位置按存档目录计算。无法核实同名目录仍是导入的涂装，请在游戏中核对。"

        row, column = positions[directory_name]
        card["position"] = {"row": row, "column": column}
        if expected:
            card["file_changes"] = [
                {"path": name, "change": ("modified" if name in actual else
                                          "missing" if file_errors.get(name) == "文件缺失" else "unreadable")}
                for name in sorted(expected) if actual.get(name) != expected[name]
            ]
        try:
            metadata = parse_header(read_header(directory / "header"))
            if metadata.name:
                card["name"] = metadata.name
            card["author"] = metadata.author
            if metadata.game_date is not None:
                card["game_date"] = metadata.game_date.isoformat()
        except (OSError, ValueError) as error:
            card["metadata_error"] = f"{directory / 'header'}：{error}"
        if not card.get("error") and (digest := actual.get("C_livery")):
            card["preview"] = {"file": str(directory / "C_livery"), "body_sha256": digest}
        if thumbnail := actual.get("bigThumb.webp"):
            card["thumbnail"] = f"thumb/save/{directory_name}?v={thumbnail}"
        return card

    def compare_saved_backup(self) -> dict:
        with (cache_guard(self.batch, self.importer.backup, self.importer.account_backup),
              locked_manifest(self.manifest_path) as manifest_data):
            if hashlib.sha256(manifest_data).hexdigest() != self.identity["manifest_sha256"]:
                raise ReviewConflict("解包清单已变化。")
            return self.restorer.preview("compare", self.importer.load(), None, None)

    def metadata_preview(self, report: dict, authors: list[dict], scan_failures: list[dict[str, str]]) -> dict:
        identities = defaultdict(set)
        for author in authors:
            identities[author_key(author["name"])].add(author["identity"])
        items = []
        for item in report["candidates"]:
            if item["status"] != "pending_import":
                continue
            card = item["card"]
            matching = identities.get(author_key(card["author"]), set())
            current = card["header_author_identity"]
            items.append({
                "id": item["id"], "directory_carid": item["carid"],
                "car_name": item["car_name"],
                "header_carid": card["header_carid"], "author_in_save": bool(matching),
                "author_identity_differs": current is not None and bool(matching - {current}),
            })
        return {"items": items, "authors": authors, "unreadable_sources": len(scan_failures),
                "scan_failures": scan_failures}

    def apply_author_choice(self, report: dict, choice: dict, authors: list[dict]) -> None:
        item = next((item for item in report["candidates"] if item["id"] == choice.get("candidate_id")), None)
        if item is None or item["status"] != "pending_import":
            raise ReviewConflict("该涂装当前不在待导入清单，请刷新预览。")
        if choice.get("confirmed") is not True:
            raise ValueError("请确认当前涂装的作者修改。")
        expected = {name: item["card"]["sha256"][name] for name in AUTHOR_FILES}
        if choice.get("header_sha256") != expected["header"] or choice.get("body_sha256") != expected["C_livery"]:
            raise ReviewConflict("暂存作者文件已变化，请刷新后重新确认。")
        if item["card"]["metadata_error"]:
            raise ReviewConflict("该 header 无法完整解析，可保留下载时的原始内容。")

        if choice["action"] == "restore_author":
            if "author_edit" not in item:
                raise ReviewConflict("该涂装当前使用原始作者信息。")
            selected = None
        else:
            if item["card"]["body_author_identity"] is None:
                raise ReviewConflict("无法读取 C_livery 的作者身份，可保留下载时的原始内容。")
            if item["card"].get("header_kind") != 3:
                raise ReviewConflict("仅支持修改普通车辆涂装。")
            selection = {"scope": choice.get("scope", "identity" if "manual_identity" in choice else "both")}
            if "author_name" in choice:
                selection["name"] = choice["author_name"]
            if "author_identity" in choice:
                selection["identity"] = choice["author_identity"]
            if "manual_identity" in choice:
                selection["manual_identity"] = choice["manual_identity"]
            card = item["card"]
            before = {"name": card["author"], "identity": card["header_author_identity"],
                      "body_identity": card["body_author_identity"]}
            try:
                selected = author_change(before, selection, authors)
            except ValueError as error:
                raise ReviewConflict(str(error)) from error

        self.author_edits.change(item, expected, selected)

    def apply_choice(self, report: dict, choice: dict) -> None:
        candidate_id, action = choice.get("candidate_id"), choice.get("action")
        old_directory = choice.get("old_directory")
        if not isinstance(candidate_id, str) or candidate_id not in self.candidates:
            raise ValueError("无效的候选编号。")
        if not isinstance(action, str) or action not in ACTIONS:
            raise ValueError("无效的审核操作。")
        item = next(item for item in report["candidates"] if item["id"] == candidate_id)
        if item["status"] == "removed":
            raise ReviewConflict("该候选已从本批删除。")
        if item["status"] in {"imported", "reverted"}:
            raise ReviewConflict("该涂装已有导入或恢复记录。")
        if action == "approve":
            if report["phase"] != "save":
                raise ReviewConflict("请先完成同批审核。")
            if item["status"] == "skipped":
                raise ReviewConflict("请先恢复该候选。")
            if item["status"] == "invalid_stage":
                raise ReviewConflict("暂存文件缺失或已变化。")
            if item["save_conflict"]:
                raise ReviewConflict(f"存档已存在目标目录：{item['save_conflict']}")
            if item["batch_conflicts"]:
                raise ReviewConflict("请返回同批审核处理同名候选。")
        if (action == "reset" and report["phase"] == "save" and item["action"] in EXCLUDED_ACTIONS
                and any(other["id"] != candidate_id and other["target_name"].casefold() == item["target_name"].casefold()
                        and other["status"] not in {"removed", "skipped", "invalid_stage"}
                        for other in report["candidates"])):
            raise ReviewConflict("请返回同批审核恢复该同名候选。")
        old_sha256 = None
        if old_directory is not None:
            selected = next((other["card"] for other in item["comparisons"] if other["kind"] == "save"
                             and other["card"]["target_name"] == old_directory), None)
            if action != "approve" or selected is None:
                raise ValueError("请选择该候选的同车存档旧版。")
            old_sha256 = choice.get("old_sha256")
            if error := old_version_problem(old_directory, old_sha256, selected["sha256"]):
                raise ReviewConflict(f"{error}请刷新审核并重新选择。")
        if action == "remove":
            _, _, removed_digests = self.deletion_files(self.candidates[candidate_id])
        decisions = report["decisions"]
        if action == "reset":
            decisions.pop(candidate_id, None)
        else:
            decisions[candidate_id] = {
                "action": action, "decided_at": datetime.now(timezone.utc).isoformat(),
                "old_directory": old_directory,
            }
            if old_sha256 is not None:
                decisions[candidate_id]["old_sha256"] = old_sha256
            if action == "remove":
                card = item.get("card")
                decisions[candidate_id]["removed_sha256"] = removed_digests
                metadata = removal_metadata(card, removed_digests) if card else {}
                decisions[candidate_id]["removed_card"] = metadata or self.recover_removal_metadata(candidate_id)

    def thumbnail(self, kind: str, key: str) -> bytes:
        with ExitStack() as locks:
            if kind == "batch" and key in self.candidates:
                locks.enter_context(cache_guard(self.batch, wait=True))
                check_path(self.batch / "candidates", directory=True)
                directory = self.batch / self.candidates[key]["staged_path"]
                check_path(directory.parent, directory=True)
            elif kind == "save" and (match := UNIT_PATTERN.fullmatch(key)) and match[2] in self.carids:
                directory = self.importer.active_save_root() / key
            else:
                raise FileNotFoundError(key)
            check_path(directory, directory=True)
            path = directory / "bigThumb.webp"
            check_path(path)
            return path.read_bytes()


def make_handler(review: ReviewBatch | None, prefix: str, *, launcher=None):
    preview = livery_preview.PreviewTool() if launcher is None else None
    navigator = NavigatorPage(launcher.store if launcher is not None else review.settings_store,
                              review.importer.location if review is not None else None,
                              author_tools=launcher is not None)
    navigator_assets = {"navigator.html": "text/html; charset=utf-8", "navigator.js": "text/javascript; charset=utf-8",
                        "navigator.css": "text/css; charset=utf-8"}
    assets = {
        "": ("index.html", "text/html; charset=utf-8"),
        "review.css": ("review.css", "text/css; charset=utf-8"),
        "review.js": ("review.js", "text/javascript; charset=utf-8"),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def respond(self, status: int, content_type: str, payload: bytes, *, cache_control: str = "no-store"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            policy = CONTENT_SECURITY_POLICY
            if urlsplit(self.path).path == prefix + "preview.html":
                policy = policy.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
            self.send_header("Content-Security-Policy", policy)
            self.end_headers()
            self.wfile.write(payload)

        def json_response(self, status: int, content: dict):
            if launcher is not None and status >= 400:
                logger.warning("请求未完成（HTTP %d）：%s", status, content.get("error", "未知原因"))
            self.respond(status, "application/json", json.dumps(content, ensure_ascii=False).encode("utf-8"))

        def route(self) -> str | None:
            path = urlsplit(self.path).path
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or not path.startswith(prefix):
                self.send_error(HTTPStatus.NOT_FOUND)
                return None
            return path[len(prefix):]

        def same_origin(self) -> bool:
            return self.headers.get("Origin") == f"http://127.0.0.1:{self.server.server_port}"

        def read_json(self, limit: int) -> dict:
            if self.headers.get_content_type() != "application/json":
                raise ValueError("请求类型必须为 application/json。")
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= limit:
                raise ValueError(f"请求体大小为 {size} 字节，允许范围为 1 至 {limit} 字节。")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("请求内容必须是 JSON 对象。")
            return data

        def review_route(self, route: str) -> tuple[ReviewBatch | None, str]:
            if launcher is None:
                return review, route
            _, _, subroute = route.partition("/")
            key, separator, subroute = subroute.partition("/")
            return (launcher.review_session(key) if separator else None), subroute

        def serve_material(self, route: str, settings_store: SettingsStore) -> bool:
            if route == "material/appearance":
                try:
                    values = appearance(settings_store.load().settings)
                except (ValueError, OSError) as error:
                    self.json_response(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                else:
                    self.json_response(HTTPStatus.OK, values)
                return True
            asset = MATERIAL_ASSETS.get(route)
            if asset is None:
                return False
            filename, content_type = asset
            cache_control = "private, max-age=31536000, immutable" if filename.startswith("beer-") else "no-store"
            self.respond(HTTPStatus.OK, content_type, (MATERIAL_DIRECTORY / filename).read_bytes(),
                         cache_control=cache_control)
            return True

        def do_GET(self):
            route = self.route()
            if route is None:
                return
            if launcher is None and route in livery_preview.ASSETS:
                filename, content_type = livery_preview.ASSETS[route]
                self.respond(HTTPStatus.OK, content_type, (Path(__file__).with_name("home_ui") / filename).read_bytes())
                return
            if launcher is None and route == "api/preview-3d":
                try:
                    self.json_response(HTTPStatus.OK, livery_preview.sources(review.settings_store.load().settings))
                except (ValueError, OSError) as error:
                    self.json_response(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            if route in navigator_assets:
                asset = Path(__file__).with_name("home_ui") / route
                self.respond(HTTPStatus.OK, navigator_assets[route], asset.read_bytes())
                return
            if route == "api/navigator/thumbnail":
                query = parse_qs(urlsplit(self.path).query)
                try:
                    image = navigator.thumbnail(query["page"][0], query["key"][0])
                except (KeyError, OSError, ValueError):
                    self.send_error(HTTPStatus.NOT_FOUND)
                else:
                    self.respond(HTTPStatus.OK, "image/webp", image)
                return
            if launcher is not None and not route.startswith("review/"):
                if not self.serve_material(route, launcher.store):
                    launcher.get(self, route)
                return
            active, route = self.review_route(route)
            if active is None:
                self.json_response(HTTPStatus.NOT_FOUND, {"error": "当前审核会话不存在，请从首页重新打开批次。"})
            elif self.serve_material(route, active.settings_store):
                return
            elif route in assets:
                filename, content_type = assets[route]
                self.respond(HTTPStatus.OK, content_type, (UI_DIRECTORY / filename).read_bytes())
            elif route == "api/review":
                self.process_review(active)
            elif route == "api/locations":
                revision = parse_qs(urlsplit(self.path).query).get("revision", [""])[0]
                try:
                    locations = active.locations_from_history(known_revision=revision)
                except (OSError, ValueError) as error:
                    self.json_response(HTTPStatus.CONFLICT, {"error": str(error)})
                else:
                    self.json_response(HTTPStatus.OK, locations)
            elif route == "api/backup-difference":
                try:
                    comparison = active.compare_saved_backup()
                except (OSError, ValueError, KeyError) as error:
                    self.json_response(HTTPStatus.CONFLICT, {"error": str(error)})
                else:
                    self.json_response(HTTPStatus.OK, comparison)
            elif route.startswith("thumb/") and len(parts := route.split("/")) == 3:
                try:
                    payload = active.thumbnail(parts[1], parts[2])
                except (OSError, ValueError) as error:
                    self.json_response(HTTPStatus.NOT_FOUND, {"error": f"缩略图读取失败：{error}"})
                else:
                    version = parse_qs(urlsplit(self.path).query).get("v", [])
                    if version and version != [hashlib.sha256(payload).hexdigest()]:
                        self.json_response(HTTPStatus.NOT_FOUND, {"error": "缩略图内容在审核后已变化，请刷新审核。"})
                        return
                    cache_control = "private, max-age=3600, immutable" if version else "no-store"
                    self.respond(HTTPStatus.OK, "image/webp", payload, cache_control=cache_control)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            route = self.route()
            if route is None:
                return
            if route == "api/navigator/pick" and launcher is not None:
                launcher.post(self, "api/pick")
                return
            if launcher is None and route == "api/pick":
                route = "api/navigator/pick"
            if route in {"api/navigator", "api/navigator/pick"} or (
                    preview is not None and route.startswith("api/preview-3d/")):
                if not self.same_origin():
                    self.json_response(HTTPStatus.FORBIDDEN, {"error": "请从本机页面发起操作。"})
                    return
                try:
                    if route.startswith("api/preview-3d/"):
                        preview.respond(self, route, self.read_json(65536))
                        return
                    data = self.read_json(4096)
                    if route.endswith("/pick"):
                        from livery_app import pick_local
                        result = pick_local(data)
                    else:
                        result = navigator.request(data)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    self.json_response(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                else:
                    self.json_response(HTTPStatus.OK, result)
                return
            if launcher is not None and not route.startswith("review/"):
                launcher.post(self, route)
                return
            active, route = self.review_route(route)
            if active is None:
                self.json_response(HTTPStatus.NOT_FOUND, {"error": "当前审核会话不存在，请从首页重新打开批次。"})
                return
            if route not in {"api/review", "api/locate"}:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            locate = route == "api/locate"
            if (locate or launcher is not None) and not self.same_origin():
                self.json_response(HTTPStatus.FORBIDDEN, {"error": "请求来源不符合要求，请从本机审核页发起操作。"})
                return
            try:
                choice = self.read_json(4096)
            except ValueError as error:
                self.json_response(HTTPStatus.BAD_REQUEST, {"error": f"审核请求格式无效：{error}"})
                return
            self.process_review(active, choice, locate=locate)

        def process_review(self, active: ReviewBatch, choice=None, *, locate=False):
            try:
                history = launcher is not None and urlsplit(self.path).query == "history=1"
                report = active.locate_in_game(choice) if locate else active.update(choice, history_only=history)
            except ReviewConflict as error:
                self.json_response(HTTPStatus.CONFLICT, {"error": str(error)})
            except (OSError, ValueError, KeyError) as error:
                self.json_response(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            else:
                report["preview_url"] = ("../../" if launcher is not None else "") + "preview.html"
                if "game_locations" in report:
                    report["navigator_url"] = ("../../" if launcher is not None else "") + "navigator.html"
                if launcher is not None and choice is not None and (notice := report.get("import_notice")):
                    if notice["error"]:
                        logger.error("%s", notice["text"])
                    else:
                        logger.info("%s", notice["text"])
                self.json_response(HTTPStatus.OK, report)

    return Handler


def start_full_batch(
    source: Path, staging_root: Path, save_path: Path, backup_root: Path = DEFAULT_BACKUP_ROOT, *,
    save_copy: bool = False, similarity_threshold: int = DEFAULT_SIMILARITY_THRESHOLD,
    expected_save: Path | None = None, progress=None, limits: UnpackLimits = DEFAULT_UNPACK_LIMITS,
) -> Path:
    location = describe_save(save_path, copy=save_copy)
    save_root = location.active_root()
    if expected_save is not None and save_root != expected_save:
        raise ValueError("当前存档版本已切换，请重新核对存档位置。")
    source = source.resolve(strict=True)
    staging_root = staging_root.resolve()
    backup_root = backup_root.resolve()
    validate_paths(download=source, staging=staging_root, backup=backup_root, save=location.account)
    if type(similarity_threshold) is not int or not 0 <= similarity_threshold <= 100:
        raise ValueError("同车型相似度必须是 0–100 的整数。")
    SaveAccount(save_root, backup_root, location, "", staging=staging_root).check_idle()

    with ExitStack() as caches:
        def backup_first(batch: Path) -> None:
            importer = SaveImporter(batch, save_root, {}, backup_root, location)
            caches.enter_context(cache_guard(batch, importer.backup))
            if progress is None:
                print(f"正在全量备份存档 {location.path}", flush=True)
                backup_manifest = importer.backup_before_scan()
                print(f"全量备份已校验 {backup_manifest}", flush=True)
            else:
                progress("backup", batch=str(batch))
                importer.backup_before_scan(progress=lambda count, total: progress("backup", count=count, total=total))
                progress("unpack", archives=0, candidates=0, errors=0)

        manifest = scan_batch(source, staging_root, before_scan=backup_first, limits=limits, manifest_fields={
            "backup_root": str(backup_root), "similarity_threshold": similarity_threshold,
            "backed_up_save": {"save_path": str(location.path), "save_root": str(save_root), "save_copy": location.is_copy},
        }, progress=(None if progress is None else
                     lambda archives, candidates, errors: progress(
                         "unpack", archives=archives, candidates=candidates, errors=errors)))
        if progress is None:
            print(f"解包清单：{manifest}", flush=True)
            scan_errors = json.loads(manifest.read_bytes())["errors"]
            if scan_errors:
                print(f"{len(scan_errors)} 个扫描错误，详情见解包清单。", file=sys.stderr)
        else:
            progress("dedupe", manifest=str(manifest))
        deduplicate_batch(manifest, location.path, backed_up_save=save_root, save_copy=location.is_copy,
                          progress=None if progress is None else lambda count, total: progress(
                              "dedupe", count=count, total=total))
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="审核与导入 FH6 涂装，或先全量备份再解包和查重。")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("manifest", type=Path, nargs="?", help="批次的 manifest.json")
    source.add_argument("--source", type=Path, help="先全量备份存档，再解包并查重此目录中的下载涂装")
    parser.add_argument("--staging-root", type=Path, help="与 --source 一起使用的新批次父目录")
    parser.add_argument("--backup-root", type=Path, help="与 --source 一起使用的全量备份根目录")
    parser.add_argument("--save-root", type=Path, help="使用指定存档或副本完成精确查重后打开审核")
    parser.add_argument("--save-copy", action="store_true", help="使用独立的 ContainersRoot 副本")
    parser.add_argument("--cars-json", type=Path, help="自定义本地车型表（默认通过 CDN 获取）")
    parser.add_argument("--no-browser", action="store_true", help="只启动本地审核服务")
    parser.add_argument("--import-approved", action="store_true", help="确认写入已审核且已打开导入与恢复的批次")
    args = parser.parse_args()
    if args.staging_root is not None and args.source is None:
        parser.error("--staging-root requires --source")
    if args.backup_root is not None and args.source is None:
        parser.error("--backup-root requires --source")
    if args.save_copy and args.save_root is None:
        parser.error("--save-copy requires --save-root")
    if args.import_approved and args.manifest is None:
        parser.error("--import-approved requires a reviewed manifest.json")
    try:
        store = SettingsStore()
        saved = store.load()
        if saved.warning:
            print(saved.warning, file=sys.stderr)
        settings = saved.settings
        manifest = args.manifest
        if args.source is not None:
            location = select_save(settings, args.save_root, copy=args.save_copy)
            manifest = start_full_batch(
                args.source, args.staging_root or settings.staging_root, location.path,
                args.backup_root or settings.backup_root, save_copy=location.is_copy,
                similarity_threshold=settings.similarity_threshold,
                limits=settings.unpack_limits,
            )
            try:
                store.remember_selection(saved, location, args.source)
            except (OSError, ValueError) as error:
                print(f"无法记住本次存档与下载目录：{error}", file=sys.stderr)
        elif args.save_root is not None:
            deduplicate_batch(manifest, args.save_root, save_copy=args.save_copy)
        if args.import_approved:
            review = ReviewBatch(manifest, cars_json=args.cars_json, settings_store=store)
            report = review.update()
            if report["phase"] != "import":
                raise ReviewConflict(report.get("import_notice", {}).get("text", "请先打开导入与恢复。"))
            report = review.update({"action": "commit_import", "confirmed": True,
                                    "plan_token": report["import"]["plan_token"]})
            notice = report.get("import_notice", {})
            print(notice.get("text") or "当前批次没有待导入的涂装。")
            return int(notice.get("error", False))
        prefix = f"/{secrets.token_urlsafe(24)}/"
        with ProcessPoolExecutor(
            max_workers=min(4, os.cpu_count() or 1), mp_context=multiprocessing.get_context("spawn"),
        ) as executor:
            review = ReviewBatch(manifest, executor, cars_json=args.cars_json, settings_store=store)
            with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(review, prefix)) as server:
                url = f"http://127.0.0.1:{server.server_port}{prefix}"
                print(f"涂装审核：{url}", flush=True)
                if not args.no_browser:
                    webbrowser.open(url)
                server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
