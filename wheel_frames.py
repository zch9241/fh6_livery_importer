"""Optional Windows frame capture for wheel navigation and trials."""
from __future__ import annotations

import csv
import ctypes as ct
import hashlib
import os
import subprocess
import sys
from collections import defaultdict
from math import ceil
from statistics import median
from threading import Event, Thread
from time import monotonic, monotonic_ns, sleep
from uuid import uuid4

from livery_metadata import read_bounded
from livery_navigation import game_pid
from livery_paths import PROJECT_ROOT, app_data_root

EXE = "PresentMon-2.6.1-x64.exe"
SHA256 = "809c339627136cb618b1c702a330045614d90bed42a9a4c74f0d817d8142845a"
TRIAL_EXE = "PresentMon-2.6.1-fh6-x64.exe"
TRIAL_SHA256 = "f88594ed84db4d451f3a78e0a3c11a0fa0b4e8e6d0f9a26d1104d226eeb76fd3"
# The official console polls every 100 ms. More frequent flushes have diminishing
# returns there. The trial build wakes on the consumer's ready event.
COLLECTORS = ((TRIAL_EXE, TRIAL_SHA256, 4), (EXE, SHA256, 10))
CAPTURE_SECONDS = 120


def collector_candidates():
    if getattr(sys, "frozen", False) and (digest := getattr(sys, "_fh6_presentmon_sha256", None)):
        yield PROJECT_ROOT / "tools" / TRIAL_EXE, digest, 4
    for exe, digest, interval in COLLECTORS:
        yield app_data_root() / "tools" / exe, digest, interval


def verify_collector(path, digest):
    if hashlib.sha256(read_bounded(path, 2**21)).hexdigest() != digest:
        raise ValueError("PresentMon 文件校验失败")


def qpc_clock():
    frequency = ct.c_longlong()
    counter = ct.c_longlong()
    kernel = ct.windll.kernel32
    if not kernel.QueryPerformanceFrequency(ct.byref(frequency)):
        raise ct.WinError()
    samples = []
    for _ in range(20):
        start = monotonic_ns()
        kernel.QueryPerformanceCounter(ct.byref(counter))
        end = monotonic_ns()
        samples.append((end - start, (start + end) // 2 - counter.value * 10**9 // frequency.value))
    return frequency.value, min(samples)[1]


def control_trace(name, code):
    # EVENT_TRACE_PROPERTIES on Win64 plus two 1024-WCHAR name buffers.
    props = ct.create_string_buffer(120 + 4096)
    ct.c_uint.from_buffer(props).value = len(props)
    ct.c_uint.from_buffer(props, 112).value = 120 + 2048
    ct.c_uint.from_buffer(props, 116).value = 120
    return ct.windll.advapi32.ControlTraceW(ct.c_ulonglong(0), ct.c_wchar_p(name), props, code)


class FrameCapture:
    """One private session name. Never stop another application's trace."""

    def __init__(self):
        self.name = "FH6Trial_" + uuid4().hex
        self.chains = defaultdict(list)
        self.delays_ns = defaultdict(list)
        self.wake: Event | None = None
        self.collector = ""
        self.flush_ms = 0
        self.error = ""
        self.cancel = Event()
        self.done = Event()
        self.until = None
        self.started = monotonic()
        self.worker = Thread(target=self._run, daemon=True)
        self.worker.start()

    def _run(self):
        try:
            if os.name != "nt" or ct.sizeof(ct.c_void_p) != 8:
                raise ValueError("帧采集需要 64 位 Windows")
            failure = ValueError("未找到 PresentMon 2.6.1")
            for path, digest, interval in collector_candidates():
                if not path.is_file():
                    continue
                try:
                    verify_collector(path, digest)
                except (OSError, ValueError) as exc:
                    failure = exc
                    continue
                pid = game_pid()
                if not pid:
                    raise ValueError("未检测到 FH6")
                if self.cancel.is_set():
                    return
                self.collector, self.flush_ms = path.name, interval
                try:
                    self._capture(path, pid)
                except (OSError, subprocess.SubprocessError) as exc:
                    if self.chains:
                        raise
                    failure = exc
                else:
                    if self.chains or self.cancel.is_set():
                        return
                    failure = ValueError("未收到帧数据，请检查 PresentMon 权限或 ETW 会话")
                # Only retry an early startup failure. Never splice two traces.
                if self.until is not None or monotonic() - self.started >= 4:
                    break
            raise failure
        except (OSError, ValueError, TypeError, KeyError, csv.Error, subprocess.SubprocessError) as exc:
            self.error = f"帧采集不可用（{exc}）"
        finally:
            self.done.set()

    def _capture(self, path, pid):
        freq, offset = qpc_clock()
        command = [str(path), "--process_id", str(pid), "--session_name", self.name,
                   "--timed", str(CAPTURE_SECONDS), "--terminate_after_timed", "--terminate_on_proc_exit",
                   "--no_track_display", "--no_track_gpu", "--no_track_input",
                   "--no_console_stats", "--output_stdout", "--qpc_time"]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as process:
            reader_done = Event()
            controller = Thread(target=self._control, args=(process, reader_done), daemon=True)
            controller.start()
            try:
                rows = csv.DictReader(line.decode("utf-8-sig") for line in process.stdout)
                for row in rows:
                    if int(row["ProcessID"]) == pid:
                        frame = int(row["TimeInQPC"]) * 10**9 // freq + offset
                        chain = row["SwapChainAddress"]
                        self.delays_ns[chain].append(monotonic_ns() - frame)
                        self.chains[chain].append(frame)
                        wake = self.wake
                        if wake is not None:
                            wake.set()
            finally:
                reader_done.set()
                controller.join()

    def _control(self, process, reader_done):
        deadline = self.started + CAPTURE_SECONDS + 1
        interval = self.flush_ms / 1000
        while process.poll() is None and monotonic() < deadline:
            # On Windows Event.wait() can round a short timeout up to ~16 ms.
            # Python's sleep uses a high-resolution timer without busy-waiting.
            sleep(interval)
            if self.cancel.is_set() or reader_done.is_set():
                break
            control_trace(self.name, 3)  # EVENT_TRACE_CONTROL_FLUSH
            if self.until is not None:
                last, stop_at = self.until
                frames = self.frames()
                if (frames and frames[-1] > last) or monotonic() >= stop_at:
                    break
        if process.poll() is None:
            # A cancellation can race the creation of the trace.
            for _ in range(10):
                if process.poll() is not None or control_trace(self.name, 1) == 0:
                    break
                sleep(.05)
            try:
                process.wait(timeout=.6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                control_trace(self.name, 1)

    def frames(self):
        return max(list(self.chains.values()), key=len, default=[])

    def delivery_stats(self, first, last):
        """Delivery ages for the same chain and inclusive bounds as the replay."""
        chain = max(self.chains, key=lambda key: len(self.chains[key]))
        delays = sorted(self.delays_ns[chain][first:last + 1])
        return {
            "collector": self.collector, "flush_ms": self.flush_ms, "samples": len(delays),
            "first_index": first, "delays_ns": self.delays_ns[chain][first:last + 1],
            "p50_ms": round(median(delays) / 1e6, 3),
            "p95_ms": round(delays[ceil(len(delays) * .95) - 1] / 1e6, 3),
            "max_ms": round(delays[-1] / 1e6, 3),
        }

    def status(self):
        if self.error:
            return self.error
        if self.done.is_set():
            return "帧采集已结束"
        frames = self.frames()[-31:]
        if frames and monotonic_ns() - frames[-1] > 3_000_000_000:
            return "帧数据延迟，请稍候"
        if len(frames) >= 2 and frames[-1] > frames[0]:
            fps = (len(frames) - 1) * 10**9 / (frames[-1] - frames[0])
            return f"近期提交 {fps:.1f} FPS"
        return "等待帧数据" if monotonic() - self.started < 4 else "暂未收到帧数据"

    def finish(self, last_ns):
        if self.until is None:
            self.until = (last_ns, monotonic() + 2)

    def close(self):
        self.cancel.set()
        self.worker.join(timeout=1.5)
