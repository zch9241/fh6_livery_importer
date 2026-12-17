from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from threading import RLock
from time import monotonic, sleep, time_ns
from uuid import uuid4

from dedupe_liveries import write_report
from import_liveries import SaveAccount
from livery_metadata import read_bounded, replace_bytes
from livery_paths import SaveLocation, app_data_root, check_path, locked_manifest
from livery_positions import game_order_revision, layout_snapshot
from livery_settings import SettingsStore, select_save
from save_author_tools import SaveAuthorTool, UNIT_PATTERN
from livery_generation import unavailable
from wheel_navigator_model import WHEEL_DELTA, Calibration, Catalogue, Livery, Measurement
from wheel_trial import suggestions


def records_path() -> Path:
    return app_data_root() / "wheel-navigator-records.json"


def completion_path(scope: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{64}", scope):
        raise ValueError("无效的定位批次。")
    return app_data_root() / "wheel-navigator" / "completed" / f"{scope}.json"


def read_location_completions(scope: str) -> dict[str, str]:
    try:
        completed = json.loads(read_bounded(completion_path(scope), 8 * 1024 * 1024))
    except FileNotFoundError:
        return {}
    if not isinstance(completed, dict):
        raise ValueError("定位完成记录格式无效。")
    return completed


def record_location_completion(scope: str, key: str, session: str) -> None:
    path = completion_path(scope)
    path.parent.mkdir(parents=True, exist_ok=True)
    check_path(path.parent, directory=True)
    completed = read_location_completions(scope)
    completed[key] = session
    write_report(path, completed, durable=True)


def read_calibration(path: Path) -> tuple[dict, bytes | None, Calibration]:
    try:
        raw = read_bounded(path, 8 * 1024 * 1024)
    except FileNotFoundError:
        return {}, None, Calibration()
    data = json.loads(raw)
    return data, raw, Calibration([Measurement.from_record(sample) for sample in data["calibration"]])


def ensure_lock(path: Path) -> None:
    try:
        with path.open("xb"):
            pass
    except FileExistsError:
        pass
    check_path(path)


def update_calibration(path: Path, expected: bytes | None, sample: Measurement | None) -> Calibration:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    ensure_lock(lock)
    with locked_manifest(lock):
        try:
            data, raw, calibration = read_calibration(path)
        except (KeyError, TypeError, ValueError):
            if sample is not None:
                raise
            raw = read_bounded(path, 8 * 1024 * 1024)
            data, calibration = {}, Calibration()
        if sample is None:
            calibration = Calibration()
        elif expected != raw:
            raise ValueError("校准记录已在另一个入口更新，请重新测量。")
        else:
            calibration.add(sample)
        data["calibration"] = [asdict(item) for item in calibration.samples]
        replace_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode(), expected=raw)
        return calibration


def calibration_view(calibration: Calibration) -> dict:
    return {
        "ready": calibration.ready, "direction": calibration.down_direction,
        "measurements": calibration.measurement_count, "retry": calibration.needs_retry,
        "samples": [
            {**asdict(sample), "notches": sample.delta / WHEEL_DELTA, "ratio": float(sample.columns_per_notch)}
            for sample in calibration.samples
        ],
    }


def account_for(location: SaveLocation, backup: Path) -> SaveAccount:
    return SaveAccount(location.path, backup, location, "")


def entry_view(entry: Livery) -> dict:
    return {"key": entry.key, "name": entry.display_name, "author": entry.author,
            "car_id": entry.car_id, "car_name": entry.car_name, "row": entry.row,
            "column": entry.column, "thumbnail": entry.thumbnail is not None, "game_date": entry.game_date}


def overlay_command(action: str, **values) -> dict:
    if os.name != "nt":
        raise ValueError("游戏内浮窗与滚轮计数需要 Windows。")
    directory = app_data_root() / "wheel-navigator"
    directory.mkdir(parents=True, exist_ok=True)
    check_path(directory, directory=True)
    lock = directory / "listener.lock"
    ensure_lock(lock)
    command = directory / f"{time_ns()}-{uuid4().hex}.request"
    response = command.with_suffix(".response")
    try:
        write_report(command, {"action": action, **values})
        # Both HTTP launchers share this Windows listener, including separately started review processes.
        launch_at = 0.0
        deadline = monotonic() + 6
        while monotonic() < deadline:
            try:
                result = json.loads(response.read_bytes())
            except FileNotFoundError:
                if monotonic() >= launch_at:
                    launch_at = monotonic() + 1.5
                    try:
                        with locked_manifest(lock):
                            launch = True
                    except OSError:
                        launch = False
                    if launch:
                        if action == "status":
                            return {"active": False}
                        overlay = ("--overlay" if getattr(sys, "frozen", False)
                                   else str(Path(__file__).with_name("wheel_navigator_overlay.py")))
                        subprocess.Popen([sys.executable, overlay, str(directory)], creationflags=subprocess.CREATE_NO_WINDOW,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                sleep(0.04)
                continue
            if result.get("error"):
                raise ValueError(result["error"])
            return result
        raise OSError("游戏内浮窗未响应，请重试定位。")
    finally:
        command.unlink(missing_ok=True)
        response.unlink(missing_ok=True)


def start_overlay(location: SaveLocation, backup: Path, revision: str, start: dict, target: dict,
                  columns: int, *, from_first: bool, capture: str = "", completion: dict | None = None,
                  trial: dict | None = None, dynamic_compensation: bool = True) -> dict:
    return overlay_command("start", save=str(location.path), save_copy=location.is_copy, backup=str(backup),
                           revision=revision, start=start, target=target, columns=columns,
                           from_first=from_first, capture=capture, completion=completion, trial=trial,
                           dynamic_compensation=dynamic_compensation)


class NavigatorPage:
    def __init__(self, store: SettingsStore, default_location: SaveLocation | None = None,
                 *, author_tools: bool = False):
        self.store = store
        self.author_tools = author_tools
        self.default_location = default_location
        self.lock = RLock()
        self.pages: dict[str, tuple[SaveLocation, Catalogue]] = {}

    @staticmethod
    def status(location: SaveLocation, backup: Path) -> dict:
        account = account_for(location, backup)
        try:
            account.check_write()
        except (OSError, ValueError) as error:
            return {"writable": False, "reason": str(error)}
        return {"writable": True, "reason": "FH6 已关闭，未检测到同步目录。"}

    def load(self, page: str, location: SaveLocation, settings) -> dict:
        account = account_for(location, settings.backup_root)
        account.read_layout_snapshot()
        catalogue = Catalogue.load(location, settings.cars_json, settings.cars_cdn_url)
        self.pages.pop(page, None)
        self.pages[page] = (location, catalogue)
        if len(self.pages) > 12:
            self.pages.pop(next(iter(self.pages)))
        try:
            calibration = calibration_view(read_calibration(records_path())[2])
        except (OSError, KeyError, TypeError, ValueError) as error:
            calibration = {**calibration_view(Calibration()), "error": str(error)}
        return {"page": page, "save": str(location.path), "copy": location.is_copy,
                "columns": catalogue.columns, "revision": catalogue.revision, "author_tools": self.author_tools,
                "order_revision": game_order_revision(catalogue.root, catalogue.entries),
                "warning": catalogue.warning, "entries": [entry_view(entry) for entry in catalogue.entries.values()],
                "status": self.status(location, settings.backup_root), "calibration": calibration}

    def thumbnail(self, page: str, key: str) -> bytes:
        with self.lock:
            location, catalogue = self.pages[page]
            path = catalogue.entries[key].thumbnail
        if path is None or location.active_root() != catalogue.root:
            raise ValueError("存档已切换或缩略图不可用，请刷新。")
        if path.parent != catalogue.root:
            check_path(path.parent, directory=True)
        return read_bounded(path, 8 * 1024 * 1024)

    def inspect(self, data: dict) -> dict:
        """Read only catalogue entries. Never open, recover or back up an author session here."""
        with self.lock:
            location, catalogue = self.pages[data["page"]]
            keys = data["keys"]
            detail = data.get("detail") is True
            if (not isinstance(keys, list) or not 1 <= len(keys) <= (1 if detail else 16)
                    or any(not isinstance(key, str) or key not in catalogue.entries for key in keys)):
                raise ValueError("请选择当前列表中的涂装。")
            if data.get("revision") != catalogue.revision:
                raise ValueError("存档已变化，请刷新位置。")

        # Tree analysis can take longer than a search. Leave the page lock free.
        tool = SaveAuthorTool(location, self.store.load().settings.backup_root)
        if tool.root != catalogue.root:
            raise ValueError("存档已切换，请刷新位置。")
        results = {}
        for key in keys:
            entry = catalogue.entries[key]
            target = catalogue.root / key
            try:
                flat = not target.is_dir()
                if not flat:
                    check_path(target, directory=True)
                _, fields = tool.read_fields(target, entry.car_id, detailed=True, flat=flat)
                if detail:
                    fields["directory"] = key
                    if self.author_tools and not flat and UNIT_PATTERN.fullmatch(key) and not fields["errors"]:
                        fields["id"] = tool.row_id(target, tool.root_id())
                        fields["undoable"] = bool(tool.history(tool.account())["heads"].get(str(target)))
                    results[key] = fields
                else:
                    results[key] = {"generation": fields["generation"], "body_sha256": fields.get("body_sha256"),
                                    "layers": fields.get("body", {}).get("stored_layers"),
                                    "diagnostics": fields["diagnostics"]}
            except (OSError, ValueError) as error:
                results[key] = {"generation": unavailable(str(error)), "errors": {"读取": str(error)}}
        if layout_snapshot(location) != (catalogue.root, catalogue.revision):
            raise ValueError("读取期间存档已变化，请刷新位置。")
        return {"results": results}

    def request(self, data: dict) -> dict:
        action = data["action"]
        if action == "inspect":
            return self.inspect(data)
        if action in ("status", "confirm", "reset", "stop", "reset_calibration"):
            return overlay_command(action, session=data.get("session"))
        with self.lock:
            settings = self.store.load().settings
            if action == "load":
                path = data.get("save")
                copy = data.get("copy", False)
                if type(copy) is not bool or (path and not Path(path).is_absolute()):
                    raise ValueError("请选择有效的存档目录。")
                location = (select_save(settings, Path(path), copy=copy) if path else
                            self.default_location or select_save(settings, None))
                return self.load(uuid4().hex, location, settings)
            page = data.get("page")
            if page not in self.pages:
                raise ValueError("此定位页面已过期，请重新选择存档。")
            location, catalogue = self.pages[page]
            if action == "suggest_fps":
                calibration = read_calibration(records_path())[2]
                return {"suggestions": suggestions(app_data_root() / "wheel-navigator" / "trials", calibration)}
            if action == "refresh":
                return self.load(page, location, settings)
            if action == "search":
                fields = (data["field"], data["field2"])
                if any(field not in ("全部字段", "车辆 ID", "车型", "涂装名", "作者") for field in fields):
                    raise ValueError("搜索字段无效。")
                entries = catalogue.search(data["query"], fields[0], data["query2"], fields[1])
                return {"keys": [entry.key for entry in entries]}
            _, revision = account_for(location, settings.backup_root).read_layout_snapshot()
            if action == "check":
                return {"changed": revision != catalogue.revision, "status": self.status(location, settings.backup_root)}
            if revision != catalogue.revision or data.get("revision") != revision:
                raise ValueError("存档已变化，请刷新位置后重新操作。")
            if action == "record":
                end = catalogue.entries[data["end"]]
                return overlay_command("record", session=data["session"], revision=revision, end=entry_view(end))
            if action in ("start", "direction", "wheel", "trial"):
                first = action == "start" and data.get("from_first") is True
                start = catalogue.positions[1, 1] if first else catalogue.entries[data["start"]]
                target = catalogue.entries[data["target"]] if action == "start" else start
                return start_overlay(location, settings.backup_root, revision, entry_view(start), entry_view(target),
                                     catalogue.columns, from_first=first, capture=action if action != "start" else "",
                                     trial=data.get("trial") if action == "trial" else None,
                                     dynamic_compensation=settings.dynamic_compensation)
        raise ValueError("定位操作无效。")
