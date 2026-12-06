from __future__ import annotations

import json
import sys
import tkinter as tk
from pathlib import Path
from time import monotonic
from uuid import uuid4

from dedupe_liveries import write_report
from import_liveries import entry_id, signature
from livery_paths import check_path, describe_save, locked_manifest
from livery_positions import game_order_revision, read_game_layout
from wheel_navigator_model import Calibration, Capture, Livery, Navigation, WHEEL_DELTA, rounded, sign, use_end_route
from wheel_navigator_service import (
    account_for, calibration_view, read_calibration, record_location_completion, records_path, update_calibration,
)
from wheel_navigator_win import WindowsWheel, keep_window_unfocused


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


class Overlay:
    def __init__(self, root: tk.Tk, directory: Path):
        self.root = root
        self.directory = directory
        self.wheel = WindowsWheel()
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(background="#18242C")
        self.window.geometry("400x145")
        self.title = tk.StringVar()
        self.text = tk.StringVar()
        self.help = tk.StringVar()
        for variable, size, color in ((self.title, 11, "#FFFFFF"), (self.text, 10, "#DDEBF2"),
                                      (self.help, 9, "#DDEBF2")):
            tk.Label(self.window, textvariable=variable, background="#18242C", foreground=color,
                     font=("Microsoft YaHei UI", size), justify="left", anchor="w", wraplength=370).pack(
                         fill="x", padx=14, pady=(8, 0))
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
        self.session = uuid4().hex
        self.account, self.revision, self.invalid = account, revision, ""
        self.order, self.design = order, design
        self.completion = data.get("completion")
        self.origin, self.target = start, target
        self.columns, self.from_first = columns, data["from_first"]
        self.calibration, self.records_revision = calibration, version
        self.capture = Capture(start, capture) if capture else None
        self.restart()
        message = self.instruction()
        if not self.capture:
            message = f"从第 {start.column} 列出发。{message}"
        return {"session": self.session, "message": message, "calibration": calibration_view(calibration),
                "waiting_end": self.waiting_end}

    def restart(self, *, allow_end_route: bool = True) -> None:
        self.start_at = monotonic()
        self.check_at = self.start_at + 1.5
        self.notice_until = 0.0
        self.keys = self.wheel.shortcuts()
        self.waiting_end = False
        self.run = None
        self.in_game = self.wheel.in_game()
        if self.capture:
            self.capture.focus_changed(self.in_game)
        elif allow_end_route and self.from_first and use_end_route(self.target.column, self.columns):
            self.waiting_end = True
        else:
            self.set_origin(self.origin)

    def set_origin(self, entry: Livery) -> None:
        self.run = Navigation(entry, self.columns, self.calibration, resume_on_focus=True)
        self.start_at = monotonic()
        self.run.focus_changed(self.in_game)

    def confirm_end(self) -> None:
        if self.waiting_end:
            self.waiting_end = False
            self.set_origin(Livery("end", 1, self.columns, 0))

    def stop(self) -> None:
        self.session = ""
        self.run = self.capture = self.account = None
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
        self.check_layout()
        if self.invalid:
            raise ValueError(self.invalid)
        if action == "confirm":
            self.confirm_end()
        elif action == "reset" and not self.capture:
            self.restart(allow_end_route=False)
        elif action == "record" and self.capture:
            if data["revision"] != self.revision:
                raise ValueError("存档已变化，请重新测量。")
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
        if self.capture:
            if self.capture.state == "paused":
                return "选择游戏中实际落点，再保存测量。"
            guidance = "请向下滚动以确认方向" if self.capture.kind == "direction" else "请在列表中段单向滚动"
            return f"{guidance} · {self.capture.delta / WHEEL_DELTA:+g} 格"
        if self.waiting_end:
            return "从首页按 ← 跳到末尾，再按 F1 确认。"
        remaining = self.run.remaining(self.target.column)
        if not remaining:
            return f"核对{self.target.position_label}的涂装。"
        direction = "向列表末端" if remaining > 0 else "向列表开头"
        if self.calibration.ratio is None:
            return f"{direction} · 初始距离 {abs(remaining)} 列。首次使用请先校准滚轮。"
        wheel = "向下" if sign(remaining) == self.calibration.down_direction else "向上"
        steps = rounded(abs(remaining) / self.calibration.ratio)
        if not steps:
            return f"已接近目标（{direction}）"
        return f"滚轮{wheel}滚 {steps} 格（{direction}）"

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

    def poll(self) -> None:
        if self.session and not self.invalid and monotonic() >= self.check_at:
            self.check_layout()
            self.check_at = monotonic() + 1.5
        for event in self.wheel.pending_events():
            session = self.capture or self.run
            if self.session and not self.invalid and session and event.received_at >= self.start_at:
                session.focus_changed(event.in_game)
                session.add(event.delta)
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
                keep_window_unfocused(self.window, position=(right - 425, top + 35) if right else None)
                self.visible = True
            label = "滚轮校准" if self.capture else f"{self.target.display_name[:34]} · {self.target.position_label}"
            self.title.set(label)
            shortcuts = "" if self.capture else "F1 确认末列 · F2 重新定位"
            if not self.capture:
                shortcuts += " · F3 结束并标记" if self.completion else " · F3 结束定位"
            self.help.set(shortcuts)
            if self.wheel.error:
                self.invalid = f"Windows 滚轮监听已停止：{self.wheel.error}"
            if self.invalid or monotonic() >= self.notice_until:
                self.text.set(self.instruction())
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
            overlay.wheel.close()
            root.destroy()


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except OSError:
        pass
