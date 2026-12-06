import logging
import os
import sys


logger = logging.getLogger("fh6.livery")
logger.addHandler(logging.NullHandler())


def supports_color(stream) -> bool:
    if not stream.isatty() or os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    if os.name != "nt":
        return True

    import ctypes
    import msvcrt
    from ctypes import wintypes

    try:
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
        mode = wintypes.DWORD()
        kernel = ctypes.windll.kernel32
        return bool(kernel.GetConsoleMode(handle, ctypes.byref(mode))
                    and kernel.SetConsoleMode(handle, mode.value | 0x0004))  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except (OSError, ValueError):
        return False


class ConsoleFormatter(logging.Formatter):
    def __init__(self, color: bool):
        super().__init__(datefmt="%H:%M:%S")
        self.color = color

    def format(self, record):
        if record.levelno >= logging.ERROR:
            label, color = "错误", 91
        elif record.levelno >= logging.WARNING:
            label, color = "警告", 93
        else:
            label, color = "信息", 96
        prefix = f"[{label}]"
        if self.color:
            prefix = f"\x1b[{color}m{prefix}\x1b[0m"
        message = record.getMessage().replace("\x1b", r"\x1b").replace("\r", r"\r")
        return f"{self.formatTime(record, self.datefmt)} {prefix} {message}"


def configure_console() -> None:
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for stream, level in ((sys.stdout, logging.INFO), (sys.stderr, logging.WARNING)):
        handler = logging.StreamHandler(stream)
        handler.setLevel(level)
        if level == logging.INFO:
            handler.addFilter(lambda record: record.levelno < logging.WARNING)
        handler.setFormatter(ConsoleFormatter(supports_color(stream)))
        logger.addHandler(handler)
