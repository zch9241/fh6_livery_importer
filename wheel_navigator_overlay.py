from __future__ import annotations

import json
import sys
import tkinter as tk
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from dedupe_liveries import write_report
from import_liveries import entry_id, signature
from livery_paths import check_path, describe_save, locked_manifest
from livery_positions import game_order_revision, read_game_layout
from wheel_dynamic import DynamicNavigation
from wheel_navigator_model import Calibration, Capture, Livery, WHEEL_DELTA, rounded, sign, use_end_route
from wheel_navigator_service import (
    account_for, calibration_view, read_calibration, record_location_completion, records_path, update_calibration,
)
from wheel_navigator_win import WindowsWheel, keep_window_unfocused
from wheel_trial import WheelTrial


def from_view(entry: dict) -> Livery:
    return Livery(entry["key"], entry["row"], entry["column"], entry["car_id"], title=entry["name"])


def design_signature(root: Path, key: str) -> tuple:
    directory = root / key
    if directory.is_dir():
        identity = tuple(entry_id(check_path(directory, directory=True)))
        body = directory / "C_livery"
    else:
        identity = ()
        body = root / f"{key}.C_livery"
    try:
        return identity, signature(check_path(body))
    except FileNotFoundError:
        return identity, None


def timed_revision(account):
    """Read only. Never touch Tk or the active session from the scan thread."""
    started = monotonic()
    _, revision = account.read_layout_snapshot()
    return revision, started, monotonic()


class OverlayWake:
    """Coalesce notifications without ever blocking the input or CSV reader on Tk."""

    def __init__(self, root):
        self.ready = Event()
        self.closed = Event()
        Thread(target=self.run, args=(root,), name="wheel-notify", daemon=True).start()

    def run(self, root):
        while self.ready.wait():
            self.ready.clear()
            if self.closed.is_set():
                return
            try:
                root.event_generate("<<WheelUpdate>>", when="tail")
            except (RuntimeError, tk.TclError):
                # The periodic poll remains usable when Tk is shutting down or
                # cannot accept cross-thread events.
                return

    def close(self):
        self.closed.set()
        self.ready.set()


class Overlay:
    run: DynamicNavigation | None = None
    dynamic_compensation: bool = True
    pending_layout: Future | None = None
    overlay_wake: OverlayWake | None = None

    def __init__(self, root: tk.Tk, directory: Path):
        self.root = root
        self.directory = directory
        self.wheel = WindowsWheel()
        self.layout_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wheel-layout")
        self.root.bind("<<WheelUpdate>>", self.on_wheel_update)
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.attributes("-alpha", .98)
        self.window.configure(background="#18242C")
        self.width = max(360, round(self.window.winfo_fpixels("4i")))
        self.title = tk.StringVar()
        self.text = tk.StringVar()
        self.name = tk.StringVar()
        self.help = tk.StringVar()
        self.window.columnconfigure(0, minsize=self.width)
        for row, (variable, size, color) in enumerate((
            (self.text, 15, "#83E3FF"), (self.title, 12, "#FFFFFF"),
            (self.name, 10, "#DDEBF2"), (self.help, 9, "#BCCDD7"),
        )):
            label = tk.Label(self.window, textvariable=variable, background="#18242C", foreground=color,
                             font=("Microsoft YaHei UI", size, "bold" if row < 2 else "normal"),
                             justify="left", anchor="w", wraplength=self.width - 32)
            label.grid(row=row, column=0, sticky="ew", padx=14, pady=(8 if not row else 2, 9 if row == 3 else 0))
            if row == 0:
                self.headline = label
        self.window.update_idletasks()
        keep_window_unfocused(self.window)
        self.window.withdraw()
        self.session = ""
        self.account = None
        self.origin = self.target = None
        self.run = self.capture = None
        self.completion = None
        self.calibration = Calibration()
        self.revision = self.invalid = ""
        self.in_game = self.visible = False
        self.waiting_end = False
        self.keys = set()
        self.last_request = monotonic()
        self.check_at = self.start_at = self.notice_until = 0.0

    def start(self, data: dict) -> dict:
        location = describe_save(Path(data["save"]), copy=data["save_copy"], recorded=True)
        account = account_for(location, Path(data["backup"]))
        root, revision = account.read_layout_snapshot()
        if revision != data["revision"]:
            raise ValueError("存档已变化，请刷新后重新定位。")
        start, target = from_view(data["start"]), from_view(data["target"])
        columns, capture = data["columns"], data["capture"]
        _, positions = read_game_layout(root)
        order = game_order_revision(root, positions)
        design = design_signature(root, target.key)
        if account.read_layout_snapshot() != (root, revision):
            raise ValueError("存档已变化，请刷新后重新定位。")
        try:
            _, version, calibration = read_calibration(records_path())
            cal_error = ""
        except (OSError, KeyError, TypeError, ValueError) as error:
            version, calibration, cal_error = None, Calibration(), str(error)
        if capture:
            if cal_error:
                raise ValueError(f"校准记录不可读，请先重置校准。{cal_error}")
            if not 1 < start.column < columns:
                raise ValueError("请先选择列表中段的起始涂装。")
            if capture == "direction" and calibration.down_direction:
                raise ValueError("已完成定向，请开始滚轮测量。")
            if capture == "wheel" and (not calibration.down_direction or calibration.ready):
                raise ValueError("请先完成定向，或重置已完成的校准。")
        measurement = None
        if capture == "trial":
            measurement = WheelTrial(start, columns, calibration, data.get("trial"))
        elif capture:
            measurement = Capture(start, capture)
        self.stop()
        self.session = uuid4().hex
        self.cal_error = cal_error
        self.account, self.revision, self.invalid = account, revision, ""
        self.order, self.design = order, design
        self.completion = data.get("completion")
        self.origin, self.target = start, target
        self.columns, self.from_first = columns, data["from_first"]
        self.dynamic_compensation = data.get("dynamic_compensation", True) is True
        self.calibration, self.records_revision = calibration, version
        self.capture = measurement
        self.restart()
        message = self.instruction()
        if not self.capture:
            message = f"从第 {start.column} 列出发。{message}"
        return {"session": self.session, "message": message, "calibration": calibration_view(calibration),
                "waiting_end": self.waiting_end}

    def restart(self, *, allow_end_route: bool = True) -> None:
        self.close_route()
        self.start_at = monotonic()
        self.check_at = self.start_at + 1.5
        self.notice_until = 0.0
        self.keys = self.wheel.shortcuts()
        self.waiting_end = False
        self.in_game = self.wheel.in_game()
        if self.capture:
            self.capture.focus_changed(self.in_game)
            if isinstance(self.capture, WheelTrial):
                self.enable_wake()
        elif allow_end_route and self.from_first and use_end_route(self.target.column, self.columns):
            self.waiting_end = True
        else:
            self.set_origin(self.origin)

    def enable_wake(self) -> None:
        if self.overlay_wake is None:
            self.overlay_wake = OverlayWake(self.root)
            self.wheel.wake = self.overlay_wake.ready

    def set_origin(self, entry: Livery) -> None:
        self.run = DynamicNavigation(entry, self.columns, self.calibration, resume_on_focus=True,
                                     dynamic_compensation=self.dynamic_compensation)
        self.start_at = monotonic()
        self.run.focus_changed(self.in_game)
        if self.calibration.ready:
            self.enable_wake()

    def confirm_end(self) -> None:
        if self.waiting_end:
            self.waiting_end = False
            self.set_origin(Livery("end", 1, self.columns, 0))

    def close_route(self) -> None:
        if isinstance(self.run, DynamicNavigation):
            self.run.close()
        self.run = None

    def stop(self) -> None:
        self.close_route()
        if self.overlay_wake is not None:
            self.wheel.wake = None
            self.overlay_wake.close()
            self.overlay_wake = None
        if self.pending_layout is not None:
            self.pending_layout.cancel()
            self.pending_layout = None
        if isinstance(self.capture, WheelTrial):
            self.capture.close()
        self.session = ""
        self.capture = self.account = None
        self.completion = None
        self.invalid = ""

    def complete(self) -> dict:
        if not self.completion:
            raise ValueError("当前会话没有批次定位记录。")
        key, session = self.completion["key"], self.session
        record_location_completion(self.completion["scope"], key, session)
        self.stop()
        self.last_request = monotonic()
        return {"message": "当前目标已标记为定位完成，可继续定位下一份。", "completion_key": key,
                "completed_session": session}

    def check_layout(self) -> None:
        try:
            root, revision = self.account.read_layout_snapshot()
            if revision == self.revision:
                return
            _, positions = read_game_layout(root)
            if (not self.capture and game_order_revision(root, positions) == self.order
                    and design_signature(root, self.target.key) == self.design):
                self.revision = revision
                return
        except (OSError, ValueError) as error:
            self.invalid = str(error)
        else:
            self.invalid = "涂装顺序或目标已变化，请刷新位置并重新定位。"
        self.close_route()

    def finish_layout_check(self) -> None:
        task = self.pending_layout
        if task is None:
            return
        self.pending_layout = None
        try:
            revision, started, finished = task.result()
        except (OSError, ValueError) as error:
            self.invalid = str(error)
        else:
            if isinstance(self.capture, WheelTrial):
                self.capture.layout_checks.append({
                    "started_at": started, "duration_ms": round((finished - started) * 1000, 3),
                })
                if revision != self.revision:
                    self.invalid = "涂装顺序或目标已变化，请刷新位置并重新定位。"
            elif revision != self.revision:
                # Ordinary navigation tolerates changes unrelated to order or target.
                self.check_layout()
        self.check_at = monotonic() + 1.5
        if self.invalid:
            if isinstance(self.capture, WheelTrial):
                self.capture.close()
            self.close_route()

    def handle(self, data: dict) -> dict:
        action = data["action"]
        if action == "start":
            return self.start(data)
        if action == "reset_calibration":
            current = update_calibration(records_path(), None, None)
            self.stop()
            return {"calibration": calibration_view(current)}
        if action == "status":
            if not self.session or data.get("session") != self.session:
                return {"active": False}
            return {"active": True, "waiting_end": self.waiting_end, "invalid": self.invalid,
                    "message": self.instruction()}
        if not self.session or data.get("session") != self.session:
            raise ValueError("当前定位会话已结束或被另一入口接管。")
        if action == "stop":
            self.stop()
            return {"message": "定位已结束。"}
        if action == "complete":
            if not self.completion or self.completion["scope"] != data.get("scope"):
                raise ValueError("定位会话不属于此批次。")
            return self.complete()
        if isinstance(self.capture, WheelTrial):
            # Never accept a record on the strength of an older background snapshot.
            self.drain_events()
            self.finish_layout_check()
            if self.invalid:
                raise ValueError(self.invalid)
        self.check_layout()
        if self.invalid:
            if isinstance(self.capture, WheelTrial):
                self.capture.close()
            raise ValueError(self.invalid)
        if action == "confirm":
            self.confirm_end()
        elif action == "reset" and not self.capture:
            self.restart(allow_end_route=False)
        elif action == "record" and self.capture:
            if data["revision"] != self.revision:
                raise ValueError("存档已变化，请重新测量。")
            if isinstance(self.capture, WheelTrial):
                self.drain_events()
                report = self.capture.report(from_view(data["end"]))
                directory = self.directory / "trials"
                directory.mkdir(exist_ok=True)
                check_path(directory, directory=True)
                path = directory / f"{self.session}.json"
                write_report(path, report, durable=True)
                self.stop()
                warning = "触及边界，汇总时排除。" if report["boundary"] else ""
                fields = ("actual_column", "estimated_column", "error", "effective_fps", "live_dynamic", "input_queue",
                          "compensated_column", "compensated_error", "boundary", "auto_fixed",
                          "frame_error", "frame_count", "measured_fps", "dynamic_column", "dynamic_error",
                          "merged_column", "merged_error")
                return {"message": f"{warning}日志已保存至 {path}",
                        "trial_result": {key: report[key] for key in fields if key in report}}
            self.capture.focus_changed(self.wheel.in_game())
            sample = self.capture.finish(from_view(data["end"]), self.columns)
            current = update_calibration(records_path(), self.records_revision, sample)
            self.stop()
            return {"message": "已保存测量记录。", "calibration": calibration_view(current)}
        else:
            raise ValueError("当前会话无法执行此操作。")
        return {"message": self.instruction(), "waiting_end": self.waiting_end}

    def instruction(self) -> str:
        if self.invalid:
            return self.invalid
        if isinstance(self.capture, WheelTrial):
            if self.capture.overflow:
                return "事件过多，请放弃并重测"
            if self.capture.state == "paused":
                return "计数已停止，请选择实际落点并记录。"
            trial = self.capture
            lines = []
            if trial.live and not trial.frame_capture.error and not trial.frame_capture.done.is_set():
                if trial.live.invalid:
                    lines.append("帧数据不完整，暂停动态估计")
                elif trial.live.column is not None:
                    lines.append(f"动态估计第 {trial.live.column} 列")
            lines.append(f"原始第 {rounded(trial.position)} 列")
            if trial.comparison:
                lines[-1] += f"  固定补偿第 {rounded(trial.comparison.position)} 列"
            if trial.frame_capture:
                lines.append(trial.frame_capture.status())
            return "\n".join(lines)
        if self.capture:
            if self.capture.reversed or self.capture.kind == "direction" and self.capture.delta > 0:
                return "方向有误，请放弃本次测量并重试"
            if self.capture.state == "paused":
                return "选择游戏中实际落点，再保存测量。"
            guidance = "请向下滚动以确认方向" if self.capture.kind == "direction" else "请在列表中段单向滚动"
            return f"{guidance}（{self.capture.delta / WHEEL_DELTA:+g} 格）"
        if self.waiting_end:
            return "从首页按 ← 跳到末尾，再按 F1 确认。"
        remaining = self.run.remaining(self.target.column)
        direction = "向列表末端" if remaining > 0 else "向列表开头"
        if self.calibration.ratio is None:
            if self.cal_error:
                return "校准记录异常，请重置校准"
            if self.calibration.needs_retry:
                return "校准结果不一致，请重新测量"
            distance = f"{direction} {abs(remaining)} 列" if remaining else "起点与目标同列"
            return f"未校准，{distance}（从起点算起）"
        if not remaining:
            return "预计已到目标列，请核对涂装"
        wheel = "向下" if sign(remaining) == self.calibration.down_direction else "向上"
        steps = rounded(abs(remaining) / self.calibration.ratio)
        if not steps:
            return f"{direction}不足半格，请手动核对"
        return f"滚轮{wheel}  约剩 {steps} 格"

    def process_requests(self) -> None:
        for request in sorted(self.directory.glob("*.request"), key=lambda path: path.name):
            try:
                data = json.loads(request.read_bytes())
                result = self.handle(data)
            except FileNotFoundError:
                continue
            except (OSError, KeyError, TypeError, ValueError) as error:
                result = {"error": str(error)}
            try:
                write_report(request.with_suffix(".response"), result)
            finally:
                request.unlink(missing_ok=True)
            self.last_request = monotonic()
        if not self.session and monotonic() - self.last_request > 5:
            self.root.quit()
        else:
            self.root.after(100, self.process_requests)

    def on_wheel_update(self, _event) -> None:
        if self.invalid:
            return
        session = self.capture or self.run
        if not isinstance(session, (WheelTrial, DynamicNavigation)):
            return
        self.drain_events()
        if self.visible and session.state == "active" and monotonic() >= self.notice_until:
            self.update_instruction()

    def update_instruction(self) -> None:
        message = self.instruction()
        if self.text.get() != message:
            self.text.set(message)

    def drain_events(self) -> None:
        for event in self.wheel.pending_events():
            session = self.capture or self.run
            if self.session and not self.invalid and session and event.received_at >= self.start_at:
                if isinstance(session, WheelTrial):
                    session.receive(event, monotonic())
                elif isinstance(session, DynamicNavigation):
                    session.receive(event)
                else:
                    session.focus_changed(event.in_game)
                    session.add(event.delta)
        if isinstance(self.run, DynamicNavigation) and not self.invalid:
            self.run.refresh_live(self.overlay_wake.ready if self.overlay_wake else None)
        if isinstance(self.capture, WheelTrial) and self.capture.live and not self.invalid:
            frames = self.capture.frame_capture
            if self.overlay_wake:
                # Arm before reading the frame list to avoid missing a tail frame.
                frames.wake = self.overlay_wake.ready
            self.capture.refresh_live()
            if not self.capture.live.pending or self.capture.overflow:
                frames.wake = None

    def poll(self) -> None:
        timed = isinstance(self.capture, WheelTrial) or isinstance(self.run, DynamicNavigation)
        if timed and self.session and not self.invalid:
            if self.pending_layout is not None:
                if self.pending_layout.done():
                    self.finish_layout_check()
            elif monotonic() >= self.check_at:
                self.pending_layout = self.layout_pool.submit(timed_revision, self.account)
        elif self.session and not self.invalid and monotonic() >= self.check_at:
            self.check_layout()
            self.check_at = monotonic() + 1.5
        self.drain_events()
        in_game = self.wheel.in_game()
        if self.session and not self.capture and in_game:
            keys = self.wheel.shortcuts()
            presses = keys - self.keys if self.in_game else set()
            self.keys = keys
            if 0x72 in presses:  # F3
                if self.completion:
                    try:
                        self.complete()
                    except (OSError, ValueError) as error:
                        self.text.set(f"未能记录定位完成：{error}")
                        self.notice_until = monotonic() + 4
                else:
                    self.stop()
            elif 0x71 in presses and not self.invalid:  # F2
                self.restart(allow_end_route=False)
            elif 0x70 in presses and not self.invalid:  # F1
                self.confirm_end()
        self.in_game = in_game
        if self.session and in_game:
            if not self.visible:
                right, top = self.wheel.game_corner()
                self.window.deiconify()
                self.window.update_idletasks()
                keep_window_unfocused(self.window, position=(right - self.width - 25, top + 35) if right else None)
                self.visible = True
            if self.capture:
                kind = "偏差实验" if isinstance(self.capture, WheelTrial) else "滚轮校准"
                title = f"{kind}    起点第 {self.origin.column} 列"
                shortcuts = "等滚动停止后切回工具，记录实际落点"
            else:
                title = f"目标  {self.target.position_label}"
                if isinstance(self.run, DynamicNavigation) and self.calibration.ready:
                    title += "    动态补偿" if self.run.dynamic else "    原始计数"
                shortcuts = ("F1 确认末列    " if self.waiting_end else "") + "F2 重新定位"
                shortcuts += "    F3 结束并标记" if self.completion else "    F3 结束定位"
            name = " ".join(self.target.display_name.split())
            for variable, value in ((self.name, name if len(name) <= 24 else name[:23] + "…"),
                                    (self.title, title), (self.help, shortcuts)):
                if variable.get() != value:
                    variable.set(value)
            if self.wheel.error:
                self.invalid = f"Windows 滚轮监听已停止：{self.wheel.error}"
                self.close_route()
            if self.invalid or monotonic() >= self.notice_until:
                self.update_instruction()
            warning = self.invalid or monotonic() < self.notice_until
            if isinstance(self.capture, WheelTrial):
                warning = warning or self.capture.overflow
            elif self.capture:
                warning = warning or self.capture.reversed or (self.capture.kind == "direction" and self.capture.delta > 0)
            elif not self.waiting_end:
                warning = warning or not self.calibration.ready
            arrived = self.run and not self.run.remaining(self.target.column)
            color = "#FFC582" if warning else "#8AF0B3" if arrived else "#83E3FF"
            if self.headline.cget("foreground") != color:
                self.headline.configure(foreground=color)
        elif self.visible:
            self.window.withdraw()
            self.visible = False
        self.root.after(25, self.poll)


def main(directory: Path) -> None:
    with locked_manifest(directory / "listener.lock"):
        root = tk.Tk()
        root.withdraw()
        overlay = Overlay(root, directory)
        try:
            overlay.process_requests()
            overlay.poll()
            root.mainloop()
        finally:
            overlay.stop()
            overlay.layout_pool.shutdown(wait=False, cancel_futures=True)
            overlay.wheel.close()
            root.destroy()


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except OSError:
        pass
