from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import re
import secrets
import subprocess
import sys
import webbrowser
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit

import livery_preview
from cache_cleanup import CacheCleanup
from dedupe_liveries import (
    check_path, dedupe_location, deduplicate_batch, load_candidates, locked_manifest, validate_dedupe, write_report,
)
from import_liveries import SaveAccount
from livery_cache_lock import cache_guard
from livery_console import configure_console, logger
from livery_paths import DEFAULT_STAGING_ROOT, SaveLocation, describe_save, detect_saves, validate_paths
from livery_settings import PATH_FIELDS, SETTINGS_SCHEMA, Settings, SettingsSnapshot, SettingsStore, parse_settings
from review_liveries import ReviewBatch, ReviewConflict, make_handler, start_full_batch
from save_author_tools import AUTHOR_OPERATION, SaveAuthorTool
from unpack_liveries import BATCH_PREFIX, scan_batch, scan_summary


HOME_UI = Path(__file__).with_name("home_ui")
RECENT_LIMIT = 20
PHASE_NAMES = {"backup": "全量备份", "unpack": "解包", "dedupe": "精确查重",
               "review": "打开审核", "verify": "校验存档", "write": "写入并回读涂装"}
REQUEST_ID = re.compile(r"[a-f0-9-]{36}")
ASSETS = {
    "": ("index.html", "text/html; charset=utf-8"),
    "home.css": ("home.css", "text/css; charset=utf-8"),
    "home.js": ("home.js", "text/javascript; charset=utf-8"),
    "appearance.js": ("appearance.js", "text/javascript; charset=utf-8"),
    "tools.js": ("tools.js", "text/javascript; charset=utf-8"),
    **livery_preview.ASSETS,
}


class FieldError(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def path_input(data: dict, field: str) -> Path:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip() or not Path(value.strip()).is_absolute():
        raise FieldError(field, "请输入完整路径，或使用浏览选择。")
    return Path(value.strip())


def read_record(path: Path) -> dict:
    check_path(path)
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict):
        raise ValueError(f"记录格式无效：{path}")
    return record


@dataclass(frozen=True)
class BatchInfo:
    path: Path
    manifest: dict
    dedupe: dict | None
    binding: tuple[SaveLocation, Path] | None
    stage: str
    imported: bool

    def summary(self) -> dict:
        return {
            "manifest": str(self.path), "created_at": self.manifest.get("created_at"),
            "stage": self.stage, "imported": self.imported,
            "save_path": str(self.binding[0].path) if self.binding else None,
            "candidate_count": len(self.manifest["candidates"]),
        }


@dataclass(frozen=True)
class BatchInputs:
    saved: SettingsSnapshot
    source: Path
    staging: Path
    location: SaveLocation | None = None
    save_root: Path | None = None
    backup: Path | None = None

    def summary(self) -> dict:
        values = {"source": str(self.source), "staging": str(self.staging)}
        if self.location is not None:
            values.update(save_path=str(self.location.path), save_root=str(self.save_root),
                          account=str(self.location.account), backup=str(self.backup) if self.backup else None)
        return values


def inspect_batch(path: Path) -> BatchInfo:
    if path.name != "manifest.json":
        raise FieldError("manifest", "请选择批次的 manifest.json。")
    check_path(path)
    path = path.resolve(strict=True)
    batch = path.parent
    check_path(batch / "candidates", directory=True)
    manifest_data = path.read_bytes()
    manifest = json.loads(manifest_data)
    candidates = load_candidates(manifest, batch)
    source = manifest.get("source_root")
    if not isinstance(source, str) or not Path(source).is_absolute():
        raise ValueError("解包清单缺少有效的下载目录。")
    bound_backup = dedupe_location(manifest["backed_up_save"]) if "backed_up_save" in manifest else None
    dedupe_path = batch / "dedupe.json"
    review_path, import_path = batch / "review.json", batch / "import.json"
    if not dedupe_path.exists(follow_symlinks=False):
        if any(record.exists(follow_symlinks=False) for record in (review_path, import_path)):
            raise ValueError("本批已有审核或导入记录，但缺少原查重报告。")
        return BatchInfo(path, manifest, None, bound_backup, "unpacked", False)

    check_path(dedupe_path)
    dedupe_data = dedupe_path.read_bytes()
    dedupe = json.loads(dedupe_data)
    identity = {
        "schema_version": 1, "batch_id": batch.name,
        "manifest_sha256": hashlib.sha256(manifest_data).hexdigest(),
    }
    validate_dedupe(dedupe, identity, candidates)
    binding = dedupe_location(dedupe)
    if bound_backup is not None and binding != bound_backup:
        raise ValueError("查重报告与本批次全量备份绑定的存档不匹配。")
    if not dedupe["cleanup_complete"]:
        if any(record.exists(follow_symlinks=False) for record in (review_path, import_path)):
            raise ValueError("本批已有审核或导入记录，请核对原查重报告是否完整。")
        return BatchInfo(path, manifest, dedupe, binding, "dedupe_pending", False)

    identity.update(dedupe_sha256=hashlib.sha256(dedupe_data).hexdigest(), save_root=str(binding[1]))
    stage, imported = "batch", False
    if review_path.exists(follow_symlinks=False):
        review = read_record(review_path)
        if any(review.get(key) != value for key, value in identity.items()):
            raise ValueError("审核记录与本批次或存档不匹配。")
        stage = review.get("phase", "batch")
        if stage not in {"batch", "save", "metadata", "import"}:
            raise ValueError("审核记录的阶段无效。")
    if import_path.exists(follow_symlinks=False):
        journal = read_record(import_path)
        if any(journal.get(key) != value for key, value in {**identity, "account_root": str(binding[0].account)}.items()):
            raise ValueError("导入记录与本批次或存档不匹配。")
        imported = bool(journal["entries"])
    return BatchInfo(path, manifest, dedupe, binding, stage, imported)


def settings_view(snapshot: SettingsSnapshot) -> dict:
    values = asdict(snapshot.settings)
    for field in PATH_FIELDS:
        if values[field] is not None:
            values[field] = str(values[field])
    return {"values": values, "revision": snapshot.revision, "warning": snapshot.warning}


def pick_local(data: dict) -> dict:
    kind, initial = data.get("kind"), data.get("initial", "")
    if kind not in ("directory", "manifest", "cars_json", "livery") or not isinstance(initial, str):
        raise ValueError("无效的路径选择请求。")
    picker = ["--picker"] if getattr(sys, "frozen", False) else ["-m", "livery_picker"]
    selection = subprocess.run(
        [sys.executable, *picker, kind, initial],
        cwd=HOME_UI.parent, capture_output=True, encoding="utf-8", errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if selection.returncode:
        reason = (selection.stderr or "").strip().splitlines()
        detail = reason[-1] if reason else "选择器没有返回诊断信息。"
        raise ValueError(f"本机选择器退出（退出码 {selection.returncode}）。{detail}\n可以直接粘贴完整路径。")
    return {"path": json.loads(selection.stdout)}


class Launcher:
    def __init__(self, store: SettingsStore, executor: ProcessPoolExecutor, worker: ThreadPoolExecutor):
        self.store = store
        self.executor = executor
        self.worker = worker
        self.lock = Lock()
        self.picker = Lock()
        self.preview_tool = livery_preview.PreviewTool()
        self.jobs: dict[str, dict] = {}
        self.sessions: dict[str, ReviewBatch] = {}
        self.session_keys: dict[Path, str] = {}
        self.recent_path = store.directory / "recent.json"

    def recent_files(self, errors: list[str] | None = None) -> list[Path]:
        try:
            items = read_record(self.recent_path)["manifests"]
            return [Path(item) for item in items if isinstance(item, str) and Path(item).is_absolute()]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as error:
            if errors is not None:
                errors.append(f"{self.recent_path}：{error}")
            return []

    def remember_batch(self, manifest: Path) -> None:
        try:
            self.store.directory.mkdir(parents=True, exist_ok=True)
            lock = self.store.directory / "recent.lock"
            try:
                with lock.open("xb"):
                    pass
            except FileExistsError:
                pass
            with locked_manifest(lock):
                paths = list(dict.fromkeys([manifest, *self.recent_files()]))[:RECENT_LIMIT]
                write_report(self.recent_path, {"manifests": [str(path) for path in paths]}, durable=True)
        except (OSError, ValueError) as error:
            logger.warning("无法保存最近批次记录：%s", error)

    def recent_batches(self, settings: Settings, errors: list[str] | None = None) -> list[dict]:
        manifests = self.recent_files(errors)
        for root in dict.fromkeys((settings.staging_root, DEFAULT_STAGING_ROOT)):
            try:
                manifests.extend(path / "manifest.json" for path in root.iterdir() if path.name.startswith(BATCH_PREFIX))
            except FileNotFoundError:
                continue
            except OSError as error:
                if errors is not None:
                    errors.append(f"{root}：{error}")
        times = {}
        for path in dict.fromkeys(manifests):
            try:
                times[path] = check_path(path).st_mtime
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                if errors is not None:
                    errors.append(f"{path}：{error}")
        recent = []
        for path in sorted(times, key=times.get, reverse=True)[:RECENT_LIMIT]:
            try:
                recent.append(inspect_batch(path).summary())
            except (OSError, ValueError, KeyError, TypeError) as error:
                recent.append({"manifest": str(path), "stage": "invalid", "error": str(error)})
        return recent

    def home(self) -> dict:
        saved = self.store.load()
        settings = saved.settings
        errors = []
        candidates, checked = detect_saves(settings.save_path, last_is_copy=settings.save_is_copy, errors=errors)
        recent_errors = []
        return {
            "settings": settings_view(saved),
            "saves": [{"path": str(item.location.path), "account": item.location.account.name,
                       "copy": item.location.is_copy, "modified_at": item.modified_at} for item in candidates],
            "checked": [str(path) for path in checked], "detection_errors": errors,
            "recent": self.recent_batches(settings, recent_errors), "recent_errors": recent_errors,
        }

    def review_session(self, key: str) -> ReviewBatch | None:
        with self.lock:
            return self.sessions.get(key)

    def open_review(self, manifest: Path) -> dict:
        with self.lock:
            key = self.session_keys.get(manifest)
        with cache_guard(manifest.parent):
            review = ReviewBatch(manifest, self.executor, settings_store=self.store)
            review.update()
            history = bool(review.importer.load()["entries"]) or review.importer.pending_restore_path() is not None
        with self.lock:
            if key is None:
                key = secrets.token_urlsafe(16)
                self.session_keys[manifest] = key
            self.sessions[key] = review
        return {"review": f"review/{key}/", "history": history}

    def author_tool(self, data: dict, *, write: bool = False) -> SaveAuthorTool:
        saved = self.store.load().settings
        copy = data.get("save_copy", False)
        if type(copy) is not bool:
            raise FieldError("save", "无效的存档副本选择。")
        try:
            location = describe_save(path_input(data, "save"), copy=copy)
            tool = SaveAuthorTool(location, saved.backup_root, saved.cars_json, saved.cars_cdn_url)
        except (OSError, ValueError) as error:
            raise FieldError("save", str(error)) from error
        if write:
            validate_paths(download=saved.download_root, staging=saved.staging_root,
                           backup=saved.backup_root, save=location.account)
        return tool

    def cache_tool(self) -> CacheCleanup:
        settings = self.store.load().settings
        candidates, _ = detect_saves(settings.save_path, last_is_copy=settings.save_is_copy)
        saves = tuple(item.location.account for item in candidates)
        return CacheCleanup(settings, saves)

    def author_session(self, data: dict) -> dict | None:
        if data.get("action") != "change":
            return None
        key = data.get("session")
        with self.lock:
            job = self.jobs.get(key) if isinstance(key, str) else None
            if (job and job["state"]["mode"] == "author" and job["request"].get("action") == "open"
                    and job["state"]["status"] == "done"):
                return job["state"]["result"]
        raise ValueError("请重新进入作者工具，完成本次全量备份。")

    def update_progress(self, key: str, phase: str, details: dict) -> None:
        with self.lock:
            state = self.jobs[key]["state"]
            changed = phase != state["phase"]
            state.update(phase=phase, progress=details)
            for name in ("manifest", "batch"):
                if name in details:
                    state[name] = details[name]
        if changed:
            logger.info("任务 %s · %s", key[-8:], PHASE_NAMES.get(phase, phase))

    def run_author(self, key: str, data: dict) -> None:
        def progress(phase: str, **details) -> None:
            self.update_progress(key, phase, details)

        logger.info("作者任务 %s 开始校验存档", key[-8:])
        try:
            tool = self.author_tool(data, write=True)
            if data["action"] == "open":
                result = tool.open(key, progress)
            else:
                result = tool.start(key, data["token"], data["target"], data["action"], data.get("author"),
                                    progress, session=self.author_session(data))
            if result.get("phase") == "aborted":
                raise ValueError("该次作者操作已中止，请刷新后重新预览。")
        except Exception as error:
            logger.error("作者任务 %s 失败：%s", key[-8:], str(error) or type(error).__name__)
            with self.lock:
                self.jobs[key]["state"].update(
                    status="error", error=str(error) or type(error).__name__,
                    field=error.field if isinstance(error, FieldError) else None,
                )
        else:
            logger.info("作者任务 %s 已完成", key[-8:])
            with self.lock:
                self.jobs[key]["state"].update(status="done", result=result)

    def prepare(self, data: dict) -> BatchInputs:
        saved = self.store.load()
        settings = saved.settings
        mode = data.get("mode")
        if mode == "dedupe_existing":
            info = inspect_batch(path_input(data, "manifest"))
            if info.stage not in {"unpacked", "dedupe_pending"}:
                raise ValueError("本批查重已经完成，请直接打开审核。")
            source, staging = Path(info.manifest["source_root"]), info.path.parent
        elif mode in ("full", "unpack", "dedupe"):
            info = None
            source, staging = path_input(data, "source"), path_input(data, "staging")
            if not source.is_dir():
                raise FieldError("source", f"下载目录不存在：{source}")
            if staging.exists() and not staging.is_dir():
                raise FieldError("staging", f"暂存位置必须是目录：{staging}")
        else:
            raise ValueError("无效的批次模式。")

        backup = path_input(data, "backup") if mode == "full" else None
        if backup is not None and backup.exists() and not backup.is_dir():
            raise FieldError("backup", f"备份位置必须是目录：{backup}")
        if mode == "dedupe":
            backup = settings.backup_root
        if mode == "unpack":
            validate_paths(download=source, staging=staging, backup=settings.backup_root)
            candidates, _ = detect_saves(settings.save_path, last_is_copy=settings.save_is_copy)
            for candidate in candidates:
                validate_paths(download=source, staging=staging, save=candidate.location.account)
            return BatchInputs(saved, source.resolve(), staging.resolve())
        try:
            if info is not None and info.binding is not None:
                location, recorded = info.binding
                save_root = location.active_root()
                if save_root != recorded:
                    raise ValueError("批次绑定的存档版本已变化。请从下载原件新建批次。")
            else:
                copy = data.get("save_copy", False)
                if type(copy) is not bool:
                    raise ValueError("无效的存档副本选择。")
                location = describe_save(path_input(data, "save"), copy=copy)
                save_root = location.active_root()
            SaveAccount(save_root, backup or settings.backup_root, location, "", staging=staging).check_idle()
        except (OSError, ValueError) as error:
            raise FieldError("save", str(error)) from error
        validate_paths(download=source, staging=staging, backup=backup, save=location.account)
        return BatchInputs(saved, source.resolve(), staging.resolve(), location, save_root,
                           backup.resolve() if backup else None)

    def preview(self, data: dict) -> dict:
        return self.prepare(data).summary()

    def job_state(self, job_id: str) -> dict | None:
        with self.lock:
            job = self.jobs.get(job_id)
            return job["state"].copy() if job else None

    def start(self, data: dict, *, author: bool = False) -> dict:
        key = data.get("id")
        pattern = AUTHOR_OPERATION if author else REQUEST_ID
        if not isinstance(key, str) or not pattern.fullmatch(key):
            raise ValueError("无效的任务编号。")
        with self.lock:
            if key in self.jobs:
                job = self.jobs[key]
                if job["request"] != data:
                    raise ReviewConflict("此任务编号已用于另一项请求。")
                return job["state"].copy()
            if any(job["state"]["status"] == "running" for job in self.jobs.values()):
                raise ReviewConflict("已有后台任务，请等待当前任务完成。")
            state = {"id": key, "mode": "author" if author else data.get("mode"), "status": "running",
                     "phase": "verify" if author else "validate"}
            self.jobs[key] = {"state": state, "request": data}
            self.worker.submit(self.run_author if author else self.run, key, data)
            return state.copy()

    def run(self, job_id: str, data: dict) -> None:
        def progress(phase: str, **details) -> None:
            self.update_progress(job_id, phase, details)

        mode = data.get("mode")
        logger.info("批次任务 %s 开始校验路径", job_id[-8:])
        try:
            if mode == "open":
                info = inspect_batch(path_input(data, "manifest"))
                if info.stage in {"unpacked", "dedupe_pending"}:
                    raise ValueError("请先完成精确查重。")
                manifest = info.path
                progress("review", manifest=str(manifest))
                result = self.open_review(manifest)
            else:
                result = self.run_batch(data, progress)
                manifest = Path(result["manifest"])
            self.remember_batch(manifest)
            if result.get("errors"):
                logger.warning("解包时遇到 %d 个问题，详情见 %s", len(result["errors"]), manifest)
            if result.get("warning"):
                logger.warning("%s", result["warning"])
            logger.info("批次任务 %s 已完成，清单：%s", job_id[-8:], manifest)
            with self.lock:
                self.jobs[job_id]["state"].update(status="done", manifest=str(manifest), result=result)
        except Exception as error:
            manifest = self.job_state(job_id).get("manifest")
            if manifest:
                self.remember_batch(Path(manifest))
            with self.lock:
                self.jobs[job_id]["state"].update(status="error", error=str(error) or type(error).__name__)
            logger.error("批次任务 %s 失败：%s", job_id[-8:], str(error) or type(error).__name__)

    def run_batch(self, data: dict, progress) -> dict:
        mode = data["mode"]
        inputs = self.prepare(data)
        saved, source, staging, location, backup = inputs.saved, inputs.source, inputs.staging, inputs.location, inputs.backup
        if data.get("confirmation") != inputs.summary():
            raise ValueError("所确认的路径或存档版本已变化，请返回重新核对。")

        def scan_progress(archives, candidates, errors):
            progress("unpack", archives=archives, candidates=candidates, errors=errors)

        def dedupe_progress(count, total):
            progress("dedupe", count=count, total=total)

        fields = {"similarity_threshold": saved.settings.similarity_threshold}
        if mode == "full":
            manifest = start_full_batch(source, staging, location.path, backup, save_copy=location.is_copy,
                                        similarity_threshold=saved.settings.similarity_threshold,
                                        expected_save=inputs.save_root, progress=progress,
                                        limits=saved.settings.unpack_limits)
        else:
            if mode == "dedupe_existing":
                manifest = path_input(data, "manifest").resolve(strict=True)
            else:
                if backup:
                    fields["backup_root"] = str(backup)
                manifest = scan_batch(
                    source, staging, manifest_fields=fields, progress=scan_progress,
                    limits=saved.settings.unpack_limits,
                    before_scan=lambda batch: progress("unpack", batch=str(batch), archives=0, candidates=0, errors=0),
                )
            if location:
                progress("dedupe", manifest=str(manifest))
                deduplicate_batch(manifest, location.path, save_copy=location.is_copy,
                                  expected_save=inputs.save_root, progress=dedupe_progress)

        result = self.batch_result(manifest)
        if mode != "dedupe_existing":
            try:
                self.store.remember_selection(saved, location, source)
            except (OSError, ValueError) as error:
                result["warning"] = f"无法记住本次路径：{error}"
        if (mode in ("full", "dedupe_existing")
                and (result["candidate_count"] or not result["errors"])):
            progress("review", manifest=str(manifest))
            result.update(self.open_review(manifest))
        return result

    def batch_result(self, manifest: Path) -> dict:
        info = inspect_batch(manifest)
        result = {**info.summary(), **scan_summary(info.manifest)}
        if info.dedupe:
            result["retained"] = sum(entry["status"] in {"review", "pending_import"}
                                     for entry in info.dedupe["candidates"])
        return result

    def get(self, handler, route: str) -> None:
        if route in ASSETS:
            filename, content_type = ASSETS[route]
            handler.respond(HTTPStatus.OK, content_type, (HOME_UI / filename).read_bytes())
            return
        try:
            if route == "api/author/thumbnail":
                query = parse_qs(urlsplit(handler.path).query)
                tool = self.author_tool({"save": query.get("save", [""])[0],
                                         "save_copy": query.get("save_copy") == ["true"]})
                handler.respond(HTTPStatus.OK, "image/webp", tool.thumbnail(query.get("target", [""])[0]))
                return
            if route == "api/home":
                result = self.home()
            elif route == "api/preview-3d":
                result = livery_preview.sources(self.store.load().settings)
            elif route == "api/cache":
                result = self.cache_tool().list()
            elif route.startswith("api/job/"):
                result = self.job_state(route.removeprefix("api/job/"))
                if result is None:
                    handler.json_response(HTTPStatus.NOT_FOUND, {"error": "找不到这项任务。若导入器已重启，请在首页重新检查批次清单。"})
                    return
            else:
                handler.send_error(HTTPStatus.NOT_FOUND)
                return
        except (OSError, ValueError) as error:
            handler.json_response(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        else:
            handler.json_response(HTTPStatus.OK, result)

    def post(self, handler, route: str) -> None:
        if not handler.same_origin():
            handler.json_response(HTTPStatus.FORBIDDEN, {"error": "请从本机首页发起操作。"})
            return
        try:
            data = handler.read_json(2 * 1024 * 1024 if route.startswith("api/cache/") else 65536)
            if route == "api/pick":
                if not self.picker.acquire(blocking=False):
                    raise ReviewConflict("本机路径选择器已打开。")
                try:
                    result = pick_local(data)
                finally:
                    self.picker.release()
            elif route == "api/inspect":
                result = self.batch_result(path_input(data, "manifest"))
            elif route == "api/preview":
                result = self.preview(data)
            elif route.startswith("api/preview-3d/"):
                self.preview_tool.respond(handler, route, data)
                return
            elif route == "api/start":
                result = self.start(data)
            elif route == "api/author/list":
                result = self.author_tool(data).list()
            elif route == "api/author/generation":
                result = self.author_tool(data).generation_batch(data["targets"])
            elif route == "api/author/detail":
                result = self.author_tool(data).detail(data["target"])
            elif route == "api/author/authors":
                result = self.author_tool(data).authors()
            elif route == "api/author/preview":
                result = self.author_tool(data, write=True).preview(
                    data["target"], data["action"], data.get("author"), session=self.author_session(data),
                )
            elif route == "api/author/start":
                result = self.start(data, author=True)
            elif route == "api/cache/detail":
                result = self.cache_tool().detail(data["kind"], data["id"])
            elif route == "api/cache/preview":
                result = self.cache_tool().preview(data["kind"], data["ids"])
            elif route == "api/cache/delete":
                result = self.cache_tool().delete(data["kind"], data["ids"], data["token"])
            elif route == "api/settings":
                if data.get("reset") is True:
                    settings = Settings()
                else:
                    settings = parse_settings({**data["values"], "schema_version": SETTINGS_SCHEMA})
                result = settings_view(self.store.save(settings, data["revision"]))
            else:
                handler.send_error(HTTPStatus.NOT_FOUND)
                return
        except ReviewConflict as error:
            handler.json_response(HTTPStatus.CONFLICT, {"error": str(error)})
        except (OSError, ValueError, KeyError, TypeError) as error:
            handler.json_response(HTTPStatus.BAD_REQUEST, {
                "error": str(error) or "无效的首页请求。",
                "field": error.field if isinstance(error, FieldError) else None,
            })
        else:
            handler.json_response(HTTPStatus.OK, result)


def main() -> int:
    configure_console()
    store = SettingsStore()
    prefix = f"/{secrets.token_urlsafe(24)}/"
    try:
        with ProcessPoolExecutor(max_workers=min(4, os.cpu_count() or 1),
                                 mp_context=multiprocessing.get_context("spawn")) as executor:
            with ThreadPoolExecutor(max_workers=1) as worker:
                app = Launcher(store, executor, worker)
                with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(None, prefix, launcher=app)) as server:
                    url = f"http://127.0.0.1:{server.server_port}{prefix}"
                    logger.info("FH6 涂装导入器：%s", url)
                    if not webbrowser.open(url):
                        logger.warning("未能自动打开浏览器，请手动打开上方地址。")
                    server.serve_forever()
    except KeyboardInterrupt:
        logger.info("涂装导入器已停止")
        return 0
    except OSError as error:
        logger.error("导入器运行失败：%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
