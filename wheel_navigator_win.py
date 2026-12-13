from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import PureWindowsPath
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from livery_navigation import GAME_EXE, win_function


WM_INPUT = 0x00FF
WM_STOP_LISTENING = 0x8000  # WM_APP
RI_MOUSE_WHEEL = 0x0400
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x0100
RIDEV_REMOVE = 0x0001
EVENT_SYSTEM_FOREGROUND = 0x0003
WNDPROC = ct.WINFUNCTYPE(wt.LPARAM, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
WINEVENTPROC = ct.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)


class WindowClass(ct.Structure):
    _fields_ = [
        ("style", wt.UINT), ("proc", WNDPROC), ("class_extra", ct.c_int), ("window_extra", ct.c_int),
        ("instance", wt.HINSTANCE), ("icon", wt.HICON), ("cursor", wt.HANDLE), ("background", wt.HBRUSH),
        ("menu", wt.LPCWSTR), ("name", wt.LPCWSTR),
    ]


class RawInputDevice(ct.Structure):
    _fields_ = [("page", wt.USHORT), ("usage", wt.USHORT), ("flags", wt.DWORD), ("target", wt.HWND)]


class RawInputHeader(ct.Structure):
    _fields_ = [("kind", wt.DWORD), ("size", wt.DWORD), ("device", wt.HANDLE), ("parameter", wt.WPARAM)]


class RawMouse(ct.Structure):
    _fields_ = [
        ("flags", wt.USHORT), ("button_word", wt.ULONG), ("raw_buttons", wt.ULONG),
        ("x", wt.LONG), ("y", wt.LONG), ("extra", wt.ULONG),
    ]


class RawMouseInput(ct.Structure):
    _fields_ = [("header", RawInputHeader), ("mouse", RawMouse)]

    def wheel_delta(self) -> int:
        if self.header.kind == 0 and self.mouse.button_word & RI_MOUSE_WHEEL:
            return ct.c_int16(self.mouse.button_word >> 16).value
        return 0


@dataclass(frozen=True)
class WheelEvent:
    received_at: float
    in_game: bool
    delta: int


class WindowsWheel:
    """Own the Raw Input window and foreground hook on a separate message loop."""

    def __init__(self):
        self.window = self.hook = self.registered = self.atom = None
        self.cached_window = None
        self.cached_game = False
        self.reported_game = None
        self.events: SimpleQueue[WheelEvent] = SimpleQueue()
        self.wake: Event | None = None
        self.error: Exception | None = None
        self.ready = Event()
        self.thread = Thread(target=self.run, name="FH6 wheel input", daemon=True)
        self.thread.start()
        self.ready.wait()
        if self.error is not None:
            self.thread.join()
            raise self.error

    def run(self) -> None:
        try:
            self.setup()
            self.publish(self.in_game())
            self.ready.set()
            message = wt.MSG()
            while True:
                result = self.get_message(ct.byref(message), None, 0, 0)
                if result == -1:
                    raise ct.WinError(ct.get_last_error())
                if result == 0 or (message.hWnd == self.window and message.message == WM_STOP_LISTENING):
                    break
                self.dispatch_message(ct.byref(message))
        except Exception as error:
            self.error = error
        finally:
            try:
                self.release()
            except OSError as error:
                if self.error is None:
                    self.error = error
            finally:
                self.ready.set()

    def setup(self) -> None:
        user = ct.WinDLL("user32", use_last_error=True)
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        hwnd, handle, boolean, dword, uint = wt.HWND, wt.HANDLE, wt.BOOL, wt.DWORD, wt.UINT
        self.foreground = win_function(user, "GetForegroundWindow", hwnd)
        self.key_state = win_function(user, "GetAsyncKeyState", wt.SHORT, ct.c_int)
        self.window_rect = win_function(user, "GetWindowRect", boolean, hwnd, ct.POINTER(wt.RECT))
        self.window_pid = win_function(user, "GetWindowThreadProcessId", dword, hwnd, wt.LPDWORD)
        self.open_process = win_function(kernel, "OpenProcess", handle, dword, boolean, dword)
        self.process_image = win_function(kernel, "QueryFullProcessImageNameW", boolean, handle,
                                          dword, wt.LPWSTR, wt.LPDWORD)
        self.close_handle = win_function(kernel, "CloseHandle", boolean, handle)
        self.register_input = win_function(user, "RegisterRawInputDevices", boolean,
                                           ct.POINTER(RawInputDevice), uint, uint)
        self.read_input = win_function(user, "GetRawInputData", uint, handle, uint, ct.c_void_p,
                                       ct.POINTER(uint), uint)
        self.default_proc = win_function(user, "DefWindowProcW", wt.LPARAM, hwnd, uint, wt.WPARAM, wt.LPARAM)
        self.get_message = win_function(user, "GetMessageW", boolean, ct.POINTER(wt.MSG), hwnd, uint, uint)
        self.dispatch_message = win_function(user, "DispatchMessageW", wt.LPARAM, ct.POINTER(wt.MSG))
        self.post_message = win_function(user, "PostMessageW", boolean, hwnd, uint, wt.WPARAM, wt.LPARAM)
        self.destroy_window = win_function(user, "DestroyWindow", boolean, hwnd)
        self.unregister_class = win_function(user, "UnregisterClassW", boolean, wt.LPCWSTR, wt.HINSTANCE)
        self.unhook_event = win_function(user, "UnhookWinEvent", boolean, handle)
        register = win_function(user, "RegisterClassW", wt.ATOM, ct.POINTER(WindowClass))
        create = win_function(user, "CreateWindowExW", hwnd, dword, wt.LPCWSTR, wt.LPCWSTR, dword,
                              ct.c_int, ct.c_int, ct.c_int, ct.c_int, hwnd, wt.HMENU, wt.HINSTANCE, ct.c_void_p)
        set_hook = win_function(user, "SetWinEventHook", handle, dword, dword, wt.HMODULE, WINEVENTPROC,
                                dword, dword, dword)
        self.instance = win_function(kernel, "GetModuleHandleW", wt.HINSTANCE, wt.LPCWSTR)(None)
        self.class_name = f"FH6WheelNavigator_{id(self)}"
        self.window_proc = WNDPROC(self.message)
        self.focus_proc = WINEVENTPROC(self.focus_event)
        window_class = WindowClass(proc=self.window_proc, instance=self.instance, name=self.class_name)
        self.atom = register(ct.byref(window_class))
        if not self.atom:
            raise ct.WinError(ct.get_last_error())
        self.window = create(0, self.class_name, "", 0, 0, 0, 0, 0, hwnd(-3), None, self.instance, None)
        if not self.window:
            raise ct.WinError(ct.get_last_error())
        self.set_registration(RIDEV_INPUTSINK, self.window)
        self.registered = True
        self.hook = set_hook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self.focus_proc,
                             0, 0, 0)  # WINEVENT_OUTOFCONTEXT
        if not self.hook:
            raise ct.WinError(ct.get_last_error())

    def set_registration(self, flags: int, target: int | None) -> None:
        device = RawInputDevice(1, 2, flags, target)  # Generic Desktop / Mouse
        if not self.register_input(ct.byref(device), 1, ct.sizeof(device)):
            raise ct.WinError(ct.get_last_error())

    def is_game_window(self, hwnd: int | None) -> bool:
        pid = wt.DWORD()
        if not hwnd or not self.window_pid(hwnd, ct.byref(pid)):
            return False
        identity = hwnd, pid.value
        if identity == self.cached_window:
            return self.cached_game
        self.cached_window, self.cached_game = identity, False
        process = self.open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if process:
            try:
                image = ct.create_unicode_buffer(32768)
                length = wt.DWORD(len(image))
                self.cached_game = bool(self.process_image(process, 0, image, ct.byref(length))
                                        and PureWindowsPath(image.value).name.casefold() == GAME_EXE)
            finally:
                self.close_handle(process)
        return self.cached_game

    def in_game(self) -> bool:
        return self.is_game_window(self.foreground())

    def shortcuts(self) -> set[int]:
        return {key for key in (0x70, 0x71, 0x72) if self.key_state(key) & 0x8000}

    def game_corner(self) -> tuple[int, int]:
        bounds = wt.RECT()
        if self.window_rect(self.foreground(), ct.byref(bounds)):
            return bounds.right, bounds.top
        return 0, 0

    def publish(self, in_game: bool, delta: int = 0) -> None:
        if in_game != self.reported_game or delta:
            self.reported_game = in_game
            self.events.put(WheelEvent(monotonic(), in_game, delta))
            wake = self.wake
            if wake is not None:
                wake.set()

    def pending_events(self):
        while True:
            try:
                yield self.events.get_nowait()
            except Empty:
                return

    def focus_event(self, _hook, _event, hwnd, _object, _child, _thread, _time) -> None:
        self.publish(self.is_game_window(hwnd))

    def message(self, hwnd, message, wparam, lparam):
        if message == WM_INPUT:
            if delta := self.read_delta(lparam):
                in_game = self.in_game()
                self.publish(in_game, delta if in_game else 0)
        return self.default_proc(hwnd, message, wparam, lparam)

    def read_delta(self, lparam: int) -> int:
        raw = RawMouseInput()
        size = wt.UINT(ct.sizeof(raw))
        copied = self.read_input(lparam, RID_INPUT, ct.byref(raw), ct.byref(size), ct.sizeof(RawInputHeader))
        return raw.wheel_delta() if copied == ct.sizeof(raw) else 0

    def close(self) -> None:
        window = self.window
        if window and not self.post_message(window, WM_STOP_LISTENING, 0, 0) and self.window:
            raise ct.WinError(ct.get_last_error())
        self.thread.join()

    def release(self) -> None:
        if self.hook:
            self.unhook_event(self.hook)
            self.hook = None
        try:
            if self.registered:
                self.set_registration(RIDEV_REMOVE, None)
                self.registered = False
        finally:
            if self.window:
                self.destroy_window(self.window)
                self.window = None
            if self.atom:
                self.unregister_class(self.class_name, self.instance)
                self.atom = None


def keep_window_unfocused(toplevel, *, position: tuple[int, int] | None = None) -> None:
    user = ct.WinDLL("user32", use_last_error=True)
    hwnd_type = wt.HWND
    ancestor = win_function(user, "GetAncestor", hwnd_type, hwnd_type, wt.UINT)
    hwnd = ancestor(toplevel.winfo_id(), 2)  # GA_ROOT, Tk's outer wrapper
    get_style = win_function(user, "GetWindowLongW", wt.LONG, hwnd_type, ct.c_int)
    set_style = win_function(user, "SetWindowLongW", wt.LONG, hwnd_type, ct.c_int, wt.LONG)
    set_position = win_function(user, "SetWindowPos", wt.BOOL, hwnd_type, hwnd_type, ct.c_int, ct.c_int,
                                ct.c_int, ct.c_int, wt.UINT)
    style = get_style(hwnd, -20)  # GWL_EXSTYLE
    if style & 0x00080000:  # WS_EX_LAYERED (Tk alpha overlay)
        style |= 0x00000020  # WS_EX_TRANSPARENT: pass pointer input through
    set_style(hwnd, -20, style | 0x08000000)  # WS_EX_NOACTIVATE
    x, y = position if position is not None else (0, 0)
    flags = 0x0031 if position is not None else 0x0033  # FRAMECHANGED, NOACTIVATE, NOSIZE, optional NOMOVE
    set_position(hwnd, hwnd_type(-1), x, y, 0, 0, flags)
