from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tkinter as tk
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from tkinter import filedialog, messagebox, ttk

from livery_metadata import read_bounded, replace_bytes
from livery_paths import app_data_root
from livery_settings import Settings, SettingsStore, select_save
from wheel_dynamic import DynamicNavigation
from wheel_navigator_model import (
    WHEEL_DELTA, Calibration, Capture, Catalogue, Livery, Measurement, rounded, sign,
    use_end_route,
)
from wheel_navigator_service import account_for

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = ImageTk = None


JUMP_MESSAGE = "请在游戏中手动按一次 ← 跳到末尾"
MOUSE_GUIDANCE = "滚动时把鼠标放在涂装栏上"
DIRECTION_LABEL = {1: "向列表末端", -1: "向列表开头"}
MODE_LABEL = {"direction": "定向", "wheel": "滚轮测量"}
STATES = {"armed": "等待切回 FH6", "active": "计数中", "paused": "已暂停"}


def table(parent, columns, *, height):
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=tuple(range(len(columns))), show="headings", height=height,
                        selectmode="browse")
    scrollbar = ttk.Scrollbar(frame, command=tree.yview)
    horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
    tree.grid(row=0, column=0, sticky="nsew")
    scrollbar.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    for index, (label, width) in enumerate(columns):
        tree.heading(index, text=label)
        tree.column(index, width=width, minwidth=48, stretch=index in (0, len(columns) - 1))
    return frame, tree


class WheelNavigator:
    def __init__(self, root: tk.Tk, save_path: Path | None, save_copy: bool, cars_json: Path | None,
                 records_path: Path):
        self.root = root
        self.save_path, self.save_copy, self.cars_json = save_path, save_copy, cars_json
        self.records_path = records_path
        self.catalogue: Catalogue | None = None
        self.account = None
        self.start_entry: Livery | None = None
        self.target: Livery | None = None
        self.nav: DynamicNavigation | None = None
        self.capture: Capture | None = None
        self.allow_end_route = False
        self.waiting_end = False
        self.wheel = None
        self.input_error = ""
        self.calibration = Calibration()
        self.records_revision: bytes | None = None
        self.records_error = ""
        self.images = []
        self.preview_key = None
        self.session_started_at = 0.0
        self.load_records()
        self.build_ui()
        from wheel_navigator_win import WindowsWheel, keep_window_unfocused

        try:
            self.wheel = WindowsWheel()
        except OSError as error:
            self.input_error = f"无法启动 Windows 滚轮监听：{error}"
        root.update_idletasks()
        keep_window_unfocused(self.overlay)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        if self.wheel is not None:
            self.poll_input()
        self.root.after(2500, self.watch_save)

    def build_ui(self):
        root = self.root
        root.title("FH6 滚轮涂装定位器")
        root.geometry("1080x780")
        root.minsize(890, 710)
        main = ttk.Frame(root, padding=(14, 12))
        main.pack(fill="both", expand=True)
        source = ttk.Frame(main)
        source.pack(fill="x")
        for label, command in (
            ("自动发现", self.auto_save), ("选择游戏存档", lambda: self.choose_save(False)),
            ("选择存档副本", lambda: self.choose_save(True)), ("刷新存档", self.refresh),
        ):
            ttk.Button(source, text=label, command=command).pack(side="left", padx=(0, 5))
        self.source_text = tk.StringVar()
        ttk.Label(main, textvariable=self.source_text, wraplength=840).pack(anchor="w", pady=(4, 8))
        search = ttk.Frame(main)
        search.pack(fill="x")
        self.query = tk.StringVar()
        self.field = tk.StringVar(value="全部字段")
        ttk.Combobox(search, textvariable=self.field, width=9, state="readonly",
                     values=("全部字段", "车辆 ID", "车型", "涂装名", "作者", "存档条目")).pack(side="left")
        search_entry = ttk.Entry(search, textvariable=self.query)
        search_entry.pack(side="left", fill="x", expand=True, padx=6)
        search_entry.bind("<Return>", lambda _event: self.set_target())
        self.result_text = tk.StringVar()
        ttk.Label(search, textvariable=self.result_text, width=14, anchor="e").pack(side="left")
        table_frame, self.results = table(main, (
            ("涂装名", 186), ("车型", 170), ("车辆 ID", 62), ("作者", 130),
            ("行列", 106), ("存档条目", 215),
        ), height=7)
        table_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.results.bind("<<TreeviewSelect>>", self.selection_changed)
        self.results.bind("<Double-1>", self.activate_result)
        self.query.trace_add("write", self.filter_results)
        self.field.trace_add("write", self.filter_results)
        self.selection_text = tk.StringVar()
        ttk.Label(main, textvariable=self.selection_text, wraplength=840).pack(anchor="w", pady=(3, 4))
        self.preview = ttk.LabelFrame(main, text="邻图", padding=(6, 3))
        self.preview.pack(fill="x", pady=(0, 7))

        tabs = ttk.Notebook(main)
        tabs.pack(fill="x")
        nav_tab, cal_tab, log_tab = [ttk.Frame(tabs, padding=8) for _ in range(3)]
        tabs.add(nav_tab, text="导航")
        tabs.add(cal_tab, text="校准")
        tabs.add(log_tab, text="测量记录")
        nav_buttons = ttk.Frame(nav_tab)
        nav_buttons.pack(fill="x")
        for label, command in (
            ("从首列开始", self.start_first), ("从所选列开始", self.start_from_selection),
            ("设为导航目标", self.set_target), ("确认已到末列", self.confirm_end),
            ("重置导航", self.reset_navigation),
        ):
            ttk.Button(nav_buttons, text=label, command=command).pack(side="left", padx=(0, 5))
        self.nav_text = tk.StringVar()
        ttk.Label(nav_tab, textvariable=self.nav_text, wraplength=820).pack(anchor="w", pady=(5, 4))
        self.cal_text = tk.StringVar()
        ttk.Label(cal_tab, textvariable=self.cal_text, wraplength=820).pack(anchor="w")
        cal_buttons = ttk.Frame(cal_tab)
        cal_buttons.pack(fill="x", pady=(4, 2))
        for kind, label in (("direction", "开始定向"), ("wheel", "开始滚轮测量")):
            ttk.Button(cal_buttons, text=label, command=lambda k=kind: self.start_capture(k)).pack(
                side="left", padx=(0, 5))
        ttk.Button(cal_buttons, text="以所选列结束并记录", command=self.finish_capture).pack(side="left", padx=(0, 5))
        ttk.Button(cal_buttons, text="放弃本次", command=self.cancel_capture).pack(side="left", padx=(0, 5))
        ttk.Button(cal_buttons, text="重置校准", command=self.reset_calibration).pack(side="left")
        self.capture_text = tk.StringVar()
        ttk.Label(cal_tab, textvariable=self.capture_text, wraplength=820).pack(anchor="w", pady=(3, 0))

        log_frame, self.log = table(log_tab, (("测量", 112), ("方向", 82), ("起点", 111),
                                             ("落点", 111), ("格数／比例", 152), ("涂装条目", 300)), height=4)
        log_frame.pack(fill="x")
        self.notice = tk.StringVar()
        ttk.Label(main, textvariable=self.notice, wraplength=840).pack(anchor="w", pady=(5, 0))

        self.overlay = tk.Toplevel(root)
        self.overlay.overrideredirect(True)
        self.overlay.attributes("-topmost", True)
        self.overlay.geometry(f"358x128+{max(0, root.winfo_screenwidth() - 386)}+40")
        self.overlay.configure(background="#18242C")
        self.overlay_target = tk.StringVar()
        self.overlay_status = tk.StringVar()
        tk.Label(self.overlay, textvariable=self.overlay_target, background="#18242C", foreground="#FFFFFF",
                 font=("Microsoft YaHei UI", 10, "bold"), wraplength=326, justify="left", anchor="w").pack(
                     fill="x", padx=13, pady=(9, 3))
        tk.Label(self.overlay, textvariable=self.overlay_status, background="#18242C", foreground="#DDEBF2",
                 font=("Microsoft YaHei UI", 9), wraplength=326, justify="left", anchor="w").pack(fill="x", padx=13)
        search_entry.focus_set()

    def auto_save(self):
        self.save_path, self.save_copy = None, False
        self.account = None
        self.refresh()

    def choose_save(self, copy):
        initial = self.save_path or (self.catalogue.root if self.catalogue else Path.home())
        path = filedialog.askdirectory(parent=self.root, initialdir=initial,
                                       title="选择副本的 ContainersRoot" if copy else "选择 current 下的 ContainersRoot")
        if path:
            self.save_path, self.save_copy = Path(path), copy
            self.account = None
            self.refresh()

    def refresh(self):
        self.clear_navigation()
        self.catalogue = self.capture = None
        self.preview_key = None
        self.notice.set(self.records_error)
        try:
            try:
                settings = SettingsStore().load().settings
            except (OSError, ValueError):
                settings = Settings()
            location = self.account.location if self.account else select_save(
                settings, self.save_path, copy=self.save_copy,
            )
            self.account = account_for(location, settings.backup_root)
            self.account.read_layout_snapshot()
            cars_json = self.cars_json if self.cars_json is not None else settings.cars_json
            self.catalogue = Catalogue.load(location, cars_json, settings.cars_cdn_url)
        except (OSError, ValueError) as error:
            self.source_text.set(str(error))
        else:
            catalogue = self.catalogue
            self.source_text.set(f"读取：{catalogue.root}   ·   {len(catalogue.entries)} 份涂装／{catalogue.columns} 列")
            warnings = [catalogue.warning, self.records_error]
            if Image is None:
                warnings.append("安装 Pillow 后可显示 WebP 缩略图。")
            self.notice.set(" ".join(filter(None, warnings)))
        self.filter_results()
        self.show_log()
        self.show_status()

    def watch_save(self):
        if self.account:
            try:
                _, revision = self.account.read_layout_snapshot()
            except (OSError, ValueError) as error:
                self.clear_navigation()
                self.catalogue = self.capture = None
                self.source_text.set(str(error))
                self.filter_results()
                self.show_status()
            else:
                if not self.catalogue or revision != self.catalogue.revision:
                    self.refresh()
                    if self.catalogue:
                        self.notice.set("检测到存档改动，已刷新游戏内位置。请重新选择起点后定位。")
        self.root.after(2500, self.watch_save)

    def selected(self, *, select_only_match: bool = False) -> Livery | None:
        selection = self.results.selection()
        if not selection and select_only_match:
            matches = self.results.get_children()
            if len(matches) == 1:
                self.results.selection_set(matches[0])
                selection = matches
        return self.catalogue.entries.get(selection[0]) if self.catalogue and selection else None

    def filter_results(self, *_):
        selected = self.selected()
        self.results.delete(*self.results.get_children())
        matches = self.catalogue.search(self.query.get(), self.field.get()) if self.catalogue else []
        for entry in matches:
            self.results.insert("", "end", iid=entry.key, values=(
                entry.display_name, entry.car_name or "—", entry.car_id, entry.author or "—",
                entry.position_label, entry.key,
            ))
        if selected and self.results.exists(selected.key):
            self.results.selection_set(selected.key)
            self.results.see(selected.key)
        self.result_text.set(f"{len(matches)} 条结果")
        self.selection_changed()

    def selection_changed(self, _event=None):
        selected = self.selected()
        if selected:
            text = f"所选  {selected.position_label} · {selected.display_name} · {selected.key}"
            if selected.metadata_error:
                text += " · 部分元数据不可读"
        else:
            text = "选中游戏当前列的涂装可设置起点。"
            if self.start_entry is not None:
                text = "已设置起点，可以搜索要定位的涂装。"
        self.selection_text.set(text)
        self.show_preview(self.target or selected or self.start_entry)

    def activate_result(self, event):
        if self.results.identify_row(event.y):
            self.set_target()

    def set_target(self):
        start = self.start_entry
        if start is None:
            self.notice.set("请先确认游戏当前列，再用「从首列开始」或「从所选列开始」设置起点。")
            return
        selected = self.selected(select_only_match=True)
        if selected is None:
            self.notice.set("请先选择要定位的涂装。")
            return
        self.target = selected
        self.show_preview(selected)
        if self.allow_end_route and use_end_route(selected.column, self.catalogue.columns):
            self.stop_navigation()
            self.waiting_end = True
            self.notice.set(f"{JUMP_MESSAGE}。到达后切回工具并点「确认已到末列」。")
            self.show_status()
            return
        self.start_navigation(start)

    def show_preview(self, target: Livery | None):
        if target is None:
            key = None
        else:
            role = "目标" if target == self.target else "起点" if target == self.start_entry else "所选"
            key = target.key, role
        if key == self.preview_key and self.preview.winfo_children():
            return
        self.preview_key = key
        for widget in self.preview.winfo_children():
            widget.destroy()
        self.images.clear()
        if target is None:
            self.preview.configure(text="邻图")
            ttk.Label(self.preview, text="选择涂装后显示附近两排。").grid(row=0, column=0, padx=6, pady=6)
            return
        self.preview.configure(text=f"邻图 · {target.position_label} · {target.display_name[:45]}")
        for index in range(5):
            self.preview.columnconfigure(index, weight=1, uniform="neighbours")
        for index, column in enumerate(self.catalogue.neighbours(target.column)):
            for row in (1, 2):
                entry = self.catalogue.positions.get((row, column))
                active = entry == target
                bg, fg = ("#D8EEF9", "#103D57") if active else ("#E8EDF1", "#23343F")
                card = tk.Frame(self.preview, background=bg, height=92)
                card.grid(row=row - 1, column=index, padx=3, pady=3, sticky="nsew")
                card.pack_propagate(False)
                image = self.thumbnail(entry)
                if image:
                    tk.Label(card, image=image, background=bg, borderwidth=0).pack(pady=(2, 0))
                    self.images.append(image)
                else:
                    tk.Label(card, text="无缩略图" if entry else "空位", background=bg, foreground=fg).pack(pady=(13, 8))
                title = entry.display_name if entry else "—"
                prefix = f"{role} · " if active else ""
                label = f"{prefix}{column} 列{'上' if row == 1 else '下'}  {title[:24]}"
                tk.Label(card, text=label, background=bg, foreground=fg, wraplength=146, justify="center").pack()

    def thumbnail(self, entry):
        if Image is None or entry is None or entry.thumbnail is None:
            return None
        try:
            data = read_bounded(entry.thumbnail, 8 * 1024 * 1024)
            with Image.open(io.BytesIO(data), formats=["WEBP"]) as source:
                if source.width * source.height > 16_000_000:
                    return None
                source.thumbnail((138, 55))
                return ImageTk.PhotoImage(source)
        except (OSError, ValueError, Image.DecompressionBombError):
            return None

    def start_first(self):
        if self.catalogue is None or not self.catalogue.columns:
            self.notice.set("请先读取含涂装的存档。")
            return
        self.set_start(self.catalogue.positions[1, 1], allow_end_route=True)

    def confirm_end(self):
        if not self.waiting_end:
            self.notice.set("请在看到跳末尾提示并到达末列后确认。")
            return
        self.start_navigation(self.catalogue.positions[1, self.catalogue.columns])

    def start_from_selection(self):
        entry = self.selected(select_only_match=True)
        if entry is None:
            self.notice.set("请在搜索结果中选中游戏当前列的一份涂装作为起点。")
            return
        self.set_start(entry)

    def set_start(self, entry: Livery, *, allow_end_route: bool = False):
        self.clear_navigation()
        self.capture = None
        self.start_entry = entry
        self.allow_end_route = allow_end_route
        self.notice.set(f"起点已设为第 {entry.column} 列。请搜索要定位的涂装，再点「设为导航目标」。")
        self.selection_changed()
        self.show_status()

    def start_navigation(self, entry):
        self.stop_navigation()
        self.capture = None
        self.waiting_end = False
        self.nav = DynamicNavigation(entry, self.catalogue.columns, self.calibration,
                                     dynamic_compensation=SettingsStore().load().settings.dynamic_compensation)
        self.session_started_at = monotonic()
        self.notice.set(f"起点已设为第 {entry.column} 列。请切回 FH6，{MOUSE_GUIDANCE}。"
                        "换菜单或用键盘、手柄移动列表后请重新确认当前列。")
        self.show_status()

    def stop_navigation(self):
        if self.nav:
            self.nav.close()
            self.nav = None

    def clear_navigation(self):
        self.stop_navigation()
        self.start_entry = self.target = None
        self.allow_end_route = False
        self.waiting_end = False

    def reset_navigation(self):
        self.clear_navigation()
        if selection := self.results.selection():
            self.results.selection_remove(*selection)
        self.selection_changed()
        self.notice.set("导航已重置。请重新设置起点，再选择目标。")
        self.show_status()

    def start_capture(self, kind):
        entry = self.selected()
        if self.wheel is None or self.input_error:
            self.notice.set(self.input_error)
            return
        if self.capture is not None:
            self.notice.set("请先记录或放弃当前样本。")
            return
        if entry is None or not 1 < entry.column < self.catalogue.columns:
            self.notice.set("请从首列和末列之间选取一份对应实际最左列的涂装。")
            return
        if kind == "direction" and self.calibration.down_direction:
            self.notice.set("方向已确定。可继续测量，或重置后重新定向。")
            return
        if kind != "direction" and not self.calibration.down_direction:
            self.notice.set("请先完成定向。")
            return
        if kind == "wheel" and self.calibration.ready:
            self.notice.set("两次滚轮测量结果已一致。如需重新测量，请点「重置校准」。")
            return
        self.clear_navigation()
        self.capture = Capture(entry, kind)
        self.session_started_at = monotonic()
        instruction = "只向下滚动几格" if kind == "direction" else "沿一个方向匀速滚动约 10 格"
        self.notice.set(f"切回游戏，把鼠标放在涂装栏上，{instruction}。画面停稳后切回工具，选择实际最左列并记录。")
        self.selection_changed()
        self.show_status()

    def finish_capture(self):
        entry = self.selected()
        if self.capture is None or entry is None:
            self.notice.set("请先开始测量，并选中实际最左列的一份涂装。")
            return
        try:
            sample = self.capture.finish(entry, self.catalogue.columns)
            self.calibration.add(sample)
        except ValueError as error:
            self.notice.set(str(error))
            return
        self.capture = None
        if self.calibration.needs_retry:
            self.notice.set(f"两次测量比例不同，请重新测量两次。{MOUSE_GUIDANCE}。")
        elif sample.kind == "wheel" and self.calibration.ready:
            self.notice.set(f"两次测量结果一致，已启用校准 · {float(sample.columns_per_notch):.3g} 列/格。")
        elif sample.kind == "wheel":
            self.notice.set(f"已记录第一次测量 · {float(sample.columns_per_notch):.3g} 列/格。请任选一个方向再测一次。")
        else:
            self.notice.set(f"已记录{MODE_LABEL[sample.kind]} · 第 {sample.start_column} 列 → 第 {sample.end_column} 列。")
        self.save_records()
        self.show_log()
        self.show_status()

    def cancel_capture(self):
        self.capture = None
        self.show_status()

    def reset_calibration(self):
        if messagebox.askokcancel("重置校准", "清除方向与校准样本，重新测量？", parent=self.root):
            self.calibration = Calibration()
            self.clear_navigation()
            self.capture = None
            self.notice.set("校准已重置。")
            self.save_records()
            self.show_log()
            self.selection_changed()
            self.show_status()

    def load_records(self):
        try:
            data = read_bounded(self.records_path, 8 * 1024 * 1024)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self.records_error = f"无法读取本工具的测量记录：{error}"
            return
        try:
            records = json.loads(data)
            calibration = Calibration([Measurement.from_record(item) for item in records["calibration"]])
        except (KeyError, TypeError, ValueError) as error:
            self.records_error = f"无法读取本工具的测量记录：{error}"
            return
        self.records_revision = data
        self.calibration = calibration

    def save_records(self):
        records = json.loads(self.records_revision) if self.records_revision is not None else {}
        records["calibration"] = [asdict(sample) for sample in self.calibration.samples]
        data = json.dumps(records, ensure_ascii=False, indent=2).encode("utf-8")
        try:
            self.records_path.parent.mkdir(parents=True, exist_ok=True)
            if self.records_revision is None and self.records_path.exists():
                raise ValueError("记录文件已存在，可能由另一个窗口写入或需要检查。")
            replace_bytes(self.records_path, data, expected=self.records_revision)
        except (OSError, ValueError) as error:
            self.notice.set(f"结果已保留在当前窗口，保存测量记录失败：{error}")
        else:
            self.records_revision = data

    def show_log(self):
        self.log.delete(*self.log.get_children())
        for sample in self.calibration.samples:
            info = f"{sample.delta / WHEEL_DELTA:+g} 格"
            mode = MODE_LABEL[sample.kind]
            if sample.kind == "wheel":
                info += f" · {float(sample.columns_per_notch):.3g} 列/格"
                if sample.legacy:
                    mode = "历史测量"
            wheel = "↑" if sample.delta > 0 else "↓"
            self.log.insert("", "end", values=(mode, f"{wheel} {DIRECTION_LABEL[sample.direction]}",
                            f"第 {sample.start_column} 列", f"第 {sample.end_column} 列", info,
                            f"{sample.start_key} → {sample.end_key}"))

    def poll_input(self):
        # Windows callbacks only enqueue data. Tk updates run inside its own event loop.
        session = self.capture or self.nav
        changed = False
        for event in self.wheel.pending_events():
            if session is None or event.received_at < self.session_started_at:
                continue
            previous = session.state
            if isinstance(session, DynamicNavigation):
                session.receive(event)
            else:
                session.focus_changed(event.in_game)
                session.add(event.delta)
            changed |= session.state != previous
            if event.delta and session.state == "active":
                changed = True
        if self.nav:
            before = self.nav.position, self.nav.dynamic
            self.nav.refresh_live()
            changed |= before != (self.nav.position, self.nav.dynamic)
        if self.wheel.error is not None:
            self.input_error = f"Windows 滚轮监听已停止：{self.wheel.error}"
            self.notice.set(self.input_error)
            if session is not None:
                session.pause()
            if self.nav:
                self.nav.close()
            self.show_status()
            return
        if changed:
            self.show_status()
        self.root.after(25, self.poll_input)

    def show_status(self):
        down = self.calibration.down_direction
        cal = f"向下滚动{DIRECTION_LABEL[down]}。" if down else "先在列表中段确认向下滚动对应的列号方向。"
        ratio = self.calibration.ratio
        if ratio is not None:
            cal += f"  测量 2/2 次，结果一致 · 双向 {float(ratio):.3g} 列/格"
        elif self.calibration.needs_retry:
            cal += "  两次比例不同，请重新测量两次。"
        else:
            cal += f"  测量 {self.calibration.measurement_count}/2 次，每次任选一个方向。"
        self.cal_text.set(cal)
        start, target, run = self.start_entry, self.target, self.nav
        self.overlay_target.set(f"{target.position_label} · {target.display_name[:44]}" if target else "滚轮涂装定位器")
        status = "请先读取存档。"
        compact = status
        if self.catalogue is not None and not self.catalogue.columns:
            status = compact = "当前存档没有涂装。"
        elif start is not None:
            origin = f"起点第 {start.column} 列 · {start.display_name[:35]}"
            status = f"{origin}。请搜索要定位的涂装，再点「设为导航目标」。"
            compact = f"{origin}\n等待选择目标"
        elif self.catalogue is not None:
            status = "请先从首列开始，或选中游戏当前列的一份涂装后从所选列开始。"
            compact = "请先设置起点"
        if self.input_error:
            compact = self.input_error
        if self.waiting_end:
            compact = f"{JUMP_MESSAGE}\n暂停计数 · 等待确认第 {self.catalogue.columns} 列"
            status = compact.replace("\n", "。")
        elif self.capture:
            capture = self.capture
            compact = f"{MODE_LABEL[capture.kind]} · {STATES[capture.state]} · {capture.delta / WHEEL_DELTA:+g} 格"
            if capture.reversed:
                compact += "\n已检测到反向，需重测"
            if capture.state != "paused":
                compact += f"\n{MOUSE_GUIDANCE}"
        elif run and target:
            state = STATES[run.state] if not self.input_error else "滚轮监听不可用"
            remaining = run.remaining(target.column)
            direction = sign(remaining)
            hint = DIRECTION_LABEL[direction] if direction else f"核对{target.position_label}缩略图"
            if ratio is not None:
                if run.state == "active":
                    state = "动态补偿" if run.dynamic else "原始计数"
                compact = f"{state} · 估计第 {rounded(run.position)} 列\n{hint}"
                if direction:
                    wheel = "向下滚" if direction == down else "向上滚"
                    ticks = rounded(abs(remaining) / ratio)
                    compact += f" · {wheel}约 {ticks} 格" if ticks else " · 已接近目标"
            else:
                compact = f"{state} · 起点第 {run.start.column} 列\n{hint}"
                if direction:
                    compact += f" · 初始列距 {abs(remaining):g} 列"
                compact += f"\n净滚 {run.wheel.ticks:+d} 格 · 待完成校准"
            if run.state != "paused":
                compact += f"\n{MOUSE_GUIDANCE}"
            status = compact.replace("\n", "。")
            if run.state == "paused":
                status += "。继续时，请按游戏当前列重新设置起点，再选择目标。"
        self.capture_text.set(compact if self.capture else
                              f"{MOUSE_GUIDANCE}。碰到边界、换菜单或中途反向时，请放弃本次。")
        self.nav_text.set(status)
        self.overlay_status.set(compact)

    def close(self):
        try:
            self.stop_navigation()
            if self.wheel:
                self.wheel.close()
        finally:
            self.root.destroy()


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="FH6 独立滚轮涂装定位器")
    parser.add_argument("--save-root", type=Path, help="存档的 ContainersRoot")
    parser.add_argument("--save-copy", action="store_true", help="读取解包后的独立存档副本")
    parser.add_argument("--cars-json", type=Path, help="自定义本地车型表（默认通过 CDN 获取）")
    args = parser.parse_args()
    if args.save_copy and args.save_root is None:
        parser.error("--save-copy 需要同时指定 --save-root")
    if os.name != "nt":
        parser.error("滚轮涂装定位器需要 Windows")
    root = tk.Tk()
    navigator = WheelNavigator(root, args.save_root, args.save_copy, args.cars_json,
                               app_data_root() / "wheel-navigator-records.json")
    try:
        root.mainloop()
    finally:
        navigator.stop_navigation()
        if navigator.wheel:
            navigator.wheel.close()


if __name__ == "__main__":
    main()
