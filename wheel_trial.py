"""Opt-in, single-focus wheel experiments. Never alter calibration records."""
from __future__ import annotations

import json
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timezone
from fractions import Fraction
from math import ceil, isfinite
from pathlib import Path
from statistics import fmean, median, pstdev
from time import monotonic
from types import SimpleNamespace

from livery_metadata import read_bounded
from wheel_dynamic import MAX_FRAME_NS, LiveDynamic, TimedEstimate as TrialEstimate, valid_fps
from wheel_frames import FrameCapture
from wheel_navigator_model import WHEEL_DELTA, Calibration, Livery, Navigation, rounded


class WheelTrial(Navigation):
    def __init__(self, start: Livery, columns: int, calibration: Calibration, options: dict):
        if not calibration.ready or not 1 < start.column < columns:
            raise ValueError("请先完成校准，再选择列表中段的起点。")
        if not isinstance(options, dict):
            raise ValueError("缺少实验条件。")
        self.condition = options.get("condition")
        self.mode = options.get("mode")
        self.fps = options.get("fps")
        if (self.condition not in ("slow", "medium", "fast", "burst", "sustained", "reverse")
                or self.mode not in ("unknown", "ratchet", "free", "other")
                or self.fps is not None and (type(self.fps) is not int or self.fps <= 0)):
            raise ValueError("请选择滚动方式和滚轮模式，帧率请留空或填写正整数。")
        super().__init__(start, columns, calibration)
        fps = options.get("effective_fps")
        self.comparison = TrialEstimate(start, columns, calibration, fps) if fps is not None else None
        self.events = []
        self.overflow = False
        self.moved = False
        self.boundary = False
        self.frame_capture = FrameCapture() if options.get("frames") is True else None
        self.live = LiveDynamic(start, columns, calibration) if self.frame_capture else None
        self.layout_checks = []

    def refresh_live(self):
        if self.live and self.live.inputs and not self.overflow:
            self.live.update(self.frame_capture.frames())

    def close(self):
        if self.frame_capture:
            self.frame_capture.wake = None
            self.frame_capture.close()

    def receive(self, event, processed_at: float) -> None:
        if self.state == "paused" or self.overflow:
            return
        if len(self.events) >= 20000:
            self.overflow = True
            return
        self.focus_changed(event.in_game)
        self.add(event.delta)
        self.moved |= bool(event.in_game and event.delta)
        self.boundary |= self.position in (1, self.columns)
        self.events.append({
            "received_at": event.received_at, "processed_at": processed_at,
            "delay_ms": (processed_at - event.received_at) * 1000,
            "in_game": event.in_game, "delta": event.delta,
            "direction": "down" if event.delta < 0 else "up" if event.delta else None,
            "ticks": self.wheel.ticks, "remainder": self.wheel.remainder,
            "position": str(self.position), "estimated_column": rounded(self.position),
        })
        if self.comparison:
            self.comparison.receive(event)
            self.boundary |= self.comparison.position in (1, self.columns)
            self.events[-1]["compensated_column"] = rounded(self.comparison.position)
        if self.live and event.in_game and event.delta:
            self.live.inputs.append(self.events[-1])
        if self.frame_capture and self.state == "paused":
            self.refresh_live()
            self.live.pause_column = self.live.column
            last = next((e for e in reversed(self.events) if e["delta"]), self.events[-1])
            self.frame_capture.finish(round(last["received_at"] * 10**9))

    def report(self, end: Livery) -> dict:
        if self.overflow:
            raise ValueError("事件过多，请放弃本次实验并缩短滚动时间。")
        if not self.moved or self.state != "paused":
            raise ValueError("请在游戏中滚动，等动画结束后切回工具再记录。")
        estimated = rounded(self.position)
        delays = sorted(e["delay_ms"] for e in self.events if e["in_game"] and e["delta"])
        report = {
            "model": "fraction-v1", "condition": self.condition, "fps": self.fps, "mode": self.mode,
            "recorded_utc": datetime.now(timezone.utc).isoformat(), "recorded_at": monotonic(),
            "columns": self.columns, "start_column": self.start.column,
            "down_direction": self.calibration.down_direction, "ratio": str(self.calibration.ratio),
            "estimated_column": estimated, "actual_column": end.column, "actual_row": end.row,
            "error": end.column - estimated, "boundary": self.boundary or end.column in (1, self.columns),
            "events": self.events,
            "layout_checks": self.layout_checks,
            "input_queue": {
                "samples": len(delays), "p50_ms": round(median(delays), 3),
                "p95_ms": round(delays[ceil(.95 * len(delays)) - 1], 3),
                "max_ms": round(delays[-1], 3), "over_50_ms": sum(delay > 50 for delay in delays),
            },
        }
        if self.comparison:
            column = rounded(self.comparison.position)
            report.update(effective_fps=self.comparison.effective_fps, compensated_column=column,
                          compensated_error=end.column - column)
        if self.frame_capture:
            capture = self.frame_capture
            if not capture.done.wait(3.3):
                report["frame_error"] = "等待尾帧超时，仅保留滚轮结果。"
            elif capture.error:
                report["frame_error"] = capture.error
            else:
                report["frame_source"] = "PresentMon-2.6.1/TimeInQPC"
                report["frames_ns"] = capture.frames()
                report["swap_chain_count"] = len(capture.chains)
                bounds = self.compare_frames(report)
                if bounds is not None:
                    report["frame_delivery"] = capture.delivery_stats(*bounds)
                    self.live.update(report["frames_ns"])
                    if self.live.column is not None and not self.live.pending:
                        report["live_dynamic"] = self.live.summary(report)
        return report

    def compare_frames(self, report) -> tuple[int, int] | None:
        """Replay by submission time and return the inclusive frame bounds."""
        frames = report["frames_ns"]
        events = [e for e in self.events if e["in_game"] and e["delta"]]
        times = [round(e["received_at"] * 10**9) for e in events]
        if (len(frames) < 2 or not times or frames[0] > times[0] or frames[-1] <= times[-1]
                or any(b <= a for a, b in zip(frames, frames[1:]))):
            report["frame_error"] = "帧数据未完整覆盖滚动，请等浮窗显示帧率后再滚动。"
            return
        first = bisect_right(frames, times[0]) - 1
        last = bisect_right(frames, times[-1])
        if any(frames[i+1] - frames[i] > MAX_FRAME_NS for i in range(first, last)):
            report["frame_error"] = "滚动期间帧间隔超过 250 ms，跳过帧模型对照。"
            return
        report["frame_count"] = last - first
        report["measured_fps"] = round((last - first) * 10**9 / (frames[last] - frames[first]), 2)
        models = {name: TrialEstimate(self.start, self.columns, self.calibration, None)
                  for name in ("dynamic", "merged")}
        if not self.comparison:
            fps = round(report["measured_fps"])
            if valid_fps(fps):
                models["compensated"] = TrialEstimate(self.start, self.columns, self.calibration, fps)
                report.update(effective_fps=fps, auto_fixed=True)
        previous_index = None
        for e, t in zip(events, times):
            index = bisect_right(frames, t) - 1
            interval = frames[index+1] - frames[index]
            event = SimpleNamespace(in_game=True, delta=e["delta"], received_at=e["received_at"])
            models["dynamic"].receive(event, interval_ns=interval)
            models["merged"].receive(event, int(index != previous_index))
            if "compensated" in models:
                models["compensated"].receive(event)
            previous_index = index
            for model in models.values():
                report["boundary"] |= model.position in (1, self.columns)
        for name, model in models.items():
            column = rounded(model.position)
            report[name + "_column"] = column
            report[name + "_error"] = report["actual_column"] - column
        return first, last


def infer_fps(report: dict) -> int | None:
    """Solve 1 + sum(min(1, gap * fps)) = observed travel in notches."""
    if report["model"] != "fraction-v1" or report["boundary"] or report["condition"] not in (
            "fast", "burst", "sustained"):
        return None
    events = [e for e in report["events"] if e["delta"]]
    if len(events) < 3 or abs(events[0]["delta"]) != WHEEL_DELTA:
        return None
    if any(e["delta"] != events[0]["delta"] or not e["in_game"] for e in events):
        return None
    start = report["start_column"]
    travel = report["actual_column"] - start
    predicted = report["estimated_column"] - start
    if not 0 < abs(travel) < abs(predicted) or travel * predicted <= 0:
        return None
    ratio = Fraction(report["ratio"])
    if ratio <= 0 or rounded(len(events) * ratio) != abs(predicted):
        return None
    times = [e["received_at"] for e in events]
    gaps = sorted(b - a for a, b in zip(times, times[1:]))
    if any(gap < 0 or not isfinite(gap) for gap in gaps):
        return None
    # Remove saturated gaps (one whole notch) until the remaining part is linear.
    remaining = abs(travel) / ratio - 1
    seconds = sum(gaps)
    while seconds > 0 and remaining > 0 and gaps:
        fps = float(remaining) / seconds
        if fps * gaps[-1] <= 1:
            return round(fps) if valid_fps(round(fps)) else None
        seconds -= gaps.pop()
        remaining -= 1
    return None


def suggestions(directory: Path, calibration: Calibration) -> list[dict]:
    groups = defaultdict(list)
    for path in directory.glob("*.json"):
        try:
            report = json.loads(read_bounded(path, 16 * 1024 * 1024))
            fps = report["fps"]
            if fps is None and report.get("measured_fps") is not None:
                fps = round(report["measured_fps"])
            if (report["ratio"] != str(calibration.ratio) or report["down_direction"] != calibration.down_direction
                    or not valid_fps(fps) or report["mode"] not in ("ratchet", "free", "unknown", "other")):
                continue
            estimate = infer_fps(report)
            if estimate:
                groups[fps, report["mode"]].append(estimate)
        except (OSError, KeyError, TypeError, ValueError, ArithmeticError):
            continue
    return [{"fps": fps, "mode": mode, "effective_fps": round(median(values)), "count": len(values),
             "low": min(values), "high": max(values)} for (fps, mode), values in sorted(groups.items())]


def summarize(reports):
    """Compare like-for-like trials, excluding observed or predicted edge hits."""
    groups = defaultdict(list)
    excluded = 0
    fields = ("model", "condition", "fps", "mode", "columns", "start_column", "down_direction", "ratio")
    for report in reports:
        if report["boundary"]:
            excluded += 1
            continue
        first = next(event["direction"] for event in report["events"] if event["delta"])
        comparison = (first, report.get("effective_fps"), "merged_error" in report)
        groups[tuple(report[key] for key in fields) + comparison].append(report)
    results = []
    for key, trials in groups.items():
        errors = [trial["actual_column"] - trial["estimated_column"] for trial in trials]
        delays = sorted(event["delay_ms"] for trial in trials for event in trial["events"] if event["delta"])
        results.append({
            **dict(zip(fields, key)), "initial_direction": key[-3], "count": len(errors),
            "mean_error": fmean(errors), "mae": fmean(map(abs, errors)), "max_abs": max(map(abs, errors)),
            "stddev": pstdev(errors), "delay_p95_ms": delays[ceil(len(delays) * .95) - 1],
        })
        if key[-2] is not None:
            paired = [abs(trial["compensated_error"]) for trial in trials]
            results[-1].update(effective_fps=key[-2], compensated_mae=fmean(paired), compensated_max_abs=max(paired))
        if key[-1]:
            for name in ("dynamic", "merged"):
                paired = [abs(trial[name + "_error"]) for trial in trials]
                results[-1][name + "_mae"] = fmean(paired)
                results[-1][name + "_max_abs"] = max(paired)
    return {"excluded_boundary": excluded, "groups": results}


if __name__ == "__main__":
    import argparse

    from livery_paths import app_data_root

    parser = argparse.ArgumentParser(description="按实验条件汇总滚轮定位误差")
    parser.add_argument("directory", nargs="?", type=Path, default=app_data_root() / "wheel-navigator" / "trials")
    paths = sorted(parser.parse_args().directory.glob("*.json"))
    if not paths:
        parser.error("没有找到偏差实验日志。")
    print(json.dumps(summarize(json.loads(path.read_bytes()) for path in paths), indent=2))
