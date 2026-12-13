from __future__ import annotations

import ctypes
import os
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import PureWindowsPath


KEY_HOLD_MS = 15
KEY_GAP_MS = 50
FOCUS_WAIT_SECONDS = 5
GAME_EXE = "forzahorizon6.exe"
ARROW_SCAN_CODES = {"←": 0x4B, "↑": 0x48, "→": 0x4D, "↓": 0x50}
MODIFIER_KEYS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, left Win, right Win


class NavigationError(ValueError):
    pass


class KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("virtual_key", wintypes.WORD), ("scan_code", wintypes.WORD),
        ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t),
    ]


class MouseInput(ctypes.Structure):
    # The Win32 INPUT union must include its largest member for the correct size.
    _fields_ = [
        ("x", wintypes.LONG), ("y", wintypes.LONG), ("data", wintypes.DWORD),
        ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t),
    ]


class InputPayload(ctypes.Union):
    _fields_ = [("mouse", MouseInput), ("keyboard", KeyboardInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("payload", InputPayload)]


def win_function(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
        ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
        ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
        ("name", wintypes.WCHAR * 260),
    ]


def game_running() -> bool:
    return game_pid() is not None


def game_pid() -> int | None:
    if os.name != "nt":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = win_function(kernel, "CreateToolhelp32Snapshot", wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD)
    arguments = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
    first = win_function(kernel, "Process32FirstW", wintypes.BOOL, *arguments)
    advance = win_function(kernel, "Process32NextW", wintypes.BOOL, *arguments)
    close = win_function(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    processes = snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if processes == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
        if not first(processes, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        while entry.name.casefold() != GAME_EXE:
            if not advance(processes, ctypes.byref(entry)):
                code = ctypes.get_last_error()
                if code == 18:  # ERROR_NO_MORE_FILES
                    return None
                raise ctypes.WinError(code)
        return entry.pid
    finally:
        close(processes)


class WindowsGame:
    def __init__(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        hwnd, handle, boolean, dword = wintypes.HWND, wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD
        self.enum_callback = ctypes.WINFUNCTYPE(boolean, hwnd, wintypes.LPARAM)
        self.enum_windows = win_function(user, "EnumWindows", boolean, self.enum_callback, wintypes.LPARAM)
        self.is_visible = win_function(user, "IsWindowVisible", boolean, hwnd)
        self.get_window = win_function(user, "GetWindow", hwnd, hwnd, wintypes.UINT)
        self.title_length = win_function(user, "GetWindowTextLengthW", ctypes.c_int, hwnd)
        self.window_pid = win_function(user, "GetWindowThreadProcessId", dword, hwnd, wintypes.LPDWORD)
        self.open_process = win_function(kernel, "OpenProcess", handle, dword, boolean, dword)
        self.process_image = win_function(kernel, "QueryFullProcessImageNameW", boolean, handle,
                                          dword, wintypes.LPWSTR, wintypes.LPDWORD)
        self.close_handle = win_function(kernel, "CloseHandle", boolean, handle)
        self.foreground = win_function(user, "GetForegroundWindow", hwnd)
        self.set_foreground = win_function(user, "SetForegroundWindow", boolean, hwnd)
        self.attach_input = win_function(user, "AttachThreadInput", boolean, dword, dword, boolean)
        self.current_thread = win_function(kernel, "GetCurrentThreadId", dword)
        self.is_minimized = win_function(user, "IsIconic", boolean, hwnd)
        self.show_window = win_function(user, "ShowWindowAsync", boolean, hwnd, ctypes.c_int)
        self.key_state = win_function(user, "GetAsyncKeyState", wintypes.SHORT, ctypes.c_int)
        self.send_input = win_function(user, "SendInput", wintypes.UINT, wintypes.UINT,
                                       ctypes.POINTER(Input), ctypes.c_int)
        self.create_mutex = win_function(kernel, "CreateMutexW", handle, ctypes.c_void_p, boolean, wintypes.LPCWSTR)
        self.wait_for_mutex = win_function(kernel, "WaitForSingleObject", dword, handle, dword)
        self.release_mutex = win_function(kernel, "ReleaseMutex", boolean, handle)

    @contextmanager
    def input_lock(self):
        mutex = self.create_mutex(None, False, "Local\\FH6LiveryImporterNavigation")
        if not mutex:
            raise NavigationError("无法启动自动定位。")
        try:
            result = self.wait_for_mutex(mutex, 0)
            if result == 0x102:  # WAIT_TIMEOUT
                raise NavigationError("已有一次自动定位正在进行。")
            if result not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
                raise NavigationError("无法启动自动定位。")
            try:
                yield
            finally:
                self.release_mutex(mutex)
        finally:
            self.close_handle(mutex)

    def game_windows(self) -> list[int]:
        windows = []
        image_path = ctypes.create_unicode_buffer(32768)

        @self.enum_callback
        def collect(hwnd, _):
            if not self.is_visible(hwnd) or self.get_window(hwnd, 4) or not self.title_length(hwnd):  # GW_OWNER
                return True
            pid = wintypes.DWORD()
            if not self.window_pid(hwnd, ctypes.byref(pid)):
                return True
            process = self.open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if process:
                try:
                    length = wintypes.DWORD(len(image_path))
                    if (self.process_image(process, 0, image_path, ctypes.byref(length))
                            and PureWindowsPath(image_path.value).name.casefold() == GAME_EXE):
                        windows.append(hwnd)
                finally:
                    self.close_handle(process)
            return True

        self.enum_windows(collect, 0)
        return windows

    def focus(self, windows: list[int]) -> int:
        if len(windows) == 1 and self.foreground() != windows[0]:
            self.activate(windows[0])

        deadline = time.monotonic() + FOCUS_WAIT_SECONDS
        while (hwnd := self.foreground()) not in windows:
            if time.monotonic() >= deadline:
                raise NavigationError(f"等待切回 FH6 超时。请重试，点击后在 {FOCUS_WAIT_SECONDS} 秒内切回游戏。")
            time.sleep(0.05)
        time.sleep(0.5)  # Allow the game to resume accepting input after activation.
        return hwnd

    def activate(self, hwnd: int) -> None:
        if self.is_minimized(hwnd):
            self.show_window(hwnd, 9)  # SW_RESTORE
        self.set_foreground(hwnd)
        foreground = self.foreground()
        if not foreground or foreground == hwnd:
            return

        # A browser click belongs to the browser's input queue. Share that queue
        # only during activation, then detach before sending any game keys.
        foreground_thread = self.window_pid(foreground, None)
        thread = self.current_thread()
        if foreground_thread and foreground_thread != thread and self.attach_input(thread, foreground_thread, True):
            try:
                if self.foreground() == foreground:
                    self.set_foreground(hwnd)
            finally:
                self.attach_input(thread, foreground_thread, False)

    def send_arrow(self, key: str, *, release: bool = False) -> None:
        flags = 0x0008 | 0x0001  # KEYEVENTF_SCANCODE | KEYEVENTF_EXTENDEDKEY
        if release:
            flags |= 0x0002  # KEYEVENTF_KEYUP
        payload = InputPayload(keyboard=KeyboardInput(0, ARROW_SCAN_CODES[key], flags, 0, 0))
        event = Input(1, payload)  # INPUT_KEYBOARD
        if self.send_input(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
            raise NavigationError("Windows 未接受方向键。请确认游戏和启动审核器的程序使用相同权限。")


def send_game_keys(keys: list[tuple[str, int]], *, hold_ms: int = KEY_HOLD_MS, gap_ms: int = KEY_GAP_MS) -> int:
    if not keys:
        return 0
    if os.name != "nt":
        raise NavigationError("自动定位需要在 Windows 上运行审核器。")

    game = WindowsGame()
    with game.input_lock():
        windows = game.game_windows()
        if not windows:
            raise NavigationError("未找到 FH6 游戏窗口。请先打开游戏的「我的涂装」。")
        hwnd = game.focus(windows)
        sent = 0
        focus_error = "游戏已离开前台，定位已停止。重试前请把选中项移回 1 行 1 列。"
        for key, count in keys:
            for _ in range(count):
                if sent:
                    time.sleep(gap_ms / 1000)
                if game.foreground() != hwnd:
                    raise NavigationError(focus_error)
                if any(game.key_state(modifier) & 0x8000 for modifier in MODIFIER_KEYS):
                    raise NavigationError("检测到修饰键仍按住，定位已停止。请松开按键并回到 1 行 1 列后重试。")
                game.send_arrow(key)
                try:
                    time.sleep(hold_ms / 1000)
                finally:
                    game.send_arrow(key, release=True)
                sent += 1
                if game.foreground() != hwnd:
                    raise NavigationError(focus_error)
    return sent
