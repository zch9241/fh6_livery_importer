"""Frame-aware wheel estimation shared by navigation and the optional trial."""
from __future__ import annotations

from bisect import bisect_right
from copy import copy
from fractions import Fraction
from time import monotonic
from types import SimpleNamespace

from wheel_frames import CAPTURE_SECONDS, FrameCapture
from wheel_navigator_model import WHEEL_DELTA, Calibration, Livery, Navigation, rounded, sign

MAX_FRAME_NS = 250_000_000


def valid_fps(value) -> bool:
    return type(value) is int and 1 <= value <= 1000


class TimedEstimate(Navigation):
    """Apply interval weights only to consecutive, same-direction full notches."""

    def __init__(self, start: Livery, columns: int, calibration: Calibration, effective_fps: int | None):
        super().__init__(start, columns, calibration)
        if effective_fps is not None and not valid_fps(effective_fps):
            raise ValueError("补偿帧率须为 1 到 1000 之间的整数。")
        self.effective_fps = effective_fps
        self.previous = None

    def receive(self, event, weight=None, *, interval_ns=None) -> None:
        self.focus_changed(event.in_game)
        delta = event.delta
        if self.state != "active" or not delta:
            return
        previous, self.previous = self.previous, None
        if abs(delta) != WHEEL_DELTA or self.wheel.remainder:
            self.add(delta)
            return
        now = round(event.received_at * 1_000_000_000)
        if previous and previous[0] == delta and now >= previous[1]:
            if interval_ns is not None:
                # Bound the denominator across thousands of unequal frame intervals.
                weight = Fraction(round(min(1, (now - previous[1]) / interval_ns) * 10**6), 10**6)
            elif weight is None:
                weight = min(1, Fraction((now - previous[1]) * self.effective_fps, 1_000_000_000))
            direction = self.calibration.column_direction(sign(delta))
            self.wheel.add(delta)
            moved = self.position + direction * weight * self.calibration.ratio
            self.position = max(Fraction(1), min(Fraction(self.columns), moved))
        else:
            self.add(delta)
        if 1 < self.position < self.columns:
            self.previous = (delta, now)


class LiveDynamic:
    """Commit closed intervals once. Replay just the pending tail on each new frame."""

    def __init__(self, start, columns, calibration, *, keep_history=True):
        self.inputs = []
        self.keep_history = keep_history
        self.frames = None
        self.pause_column = None
        self._reset(start, columns, calibration)

    def _reset(self, start, columns, calibration):
        self.confirmed = TimedEstimate(start, columns, calibration, None)
        self.preview = None
        self.column = None
        self.invalid = False
        self.seen = self.cursor = self.checked = 0
        self.previewed = 0

    @property
    def pending(self):
        return self.cursor < len(self.inputs) and not self.invalid

    def update(self, frames):
        self._advance(frames)
        if not self.keep_history and self.cursor:
            del self.inputs[:self.cursor]
            self.previewed -= self.cursor
            self.cursor = 0

    def _advance(self, frames):
        # The reader only appends. Limit searches to this snapshot, including
        # when a new present arrives between the search and the weight calculation.
        n = len(frames)
        if not self.inputs or not n:
            return
        if self.frames is not frames:
            if self.frames is not None:
                model = self.confirmed
                self._reset(model.start, model.columns, model.calibration)
                if not self.keep_history:
                    # Navigation has already committed the preceding distance.
                    self.confirmed = model
                    model.previous = None
            self.frames = frames
        if self.invalid or (self.seen == n and self.previewed == len(self.inputs)):
            return
        self.column = None
        if any(frames[i] <= frames[i-1] for i in range(max(1, self.seen), n)):
            self.invalid = True
            return
        if n != self.seen:
            self.preview = None
            self.previewed = self.cursor
            self.seen = n
        if n < 2:
            return
        for i in range(self.previewed, len(self.inputs)):
            entry = self.inputs[i]
            t = round(entry["received_at"] * 10**9)
            right = bisect_right(frames, t, 0, n)
            if not right:
                self.invalid = True
                return
            if right == n:
                if t - frames[n-1] > MAX_FRAME_NS:
                    return
                if self.preview is None:
                    # Preserve wheel remainder, direction and boundary state on rollback.
                    self.preview = copy(self.confirmed)
                    self.preview.wheel = copy(self.confirmed.wheel)
                right -= 1
            else:
                # Also check intervals without wheel input between two bursts.
                if any(frames[k] - frames[k-1] > MAX_FRAME_NS
                       for k in range(self.checked or right, right + 1)):
                    self.invalid = True
                    return
                self.checked = right + 1
                self.cursor = i + 1
            interval = frames[right] - frames[right-1]
            if interval > MAX_FRAME_NS:
                return
            model = self.preview or self.confirmed
            event = SimpleNamespace(in_game=True, received_at=entry["received_at"], delta=entry["delta"])
            if entry.get("reset_direction"):
                model.previous = None
            model.receive(event, interval_ns=interval)
            if self.preview is not None:
                entry.setdefault("provisional_column", rounded(model.position))
            else:
                entry["live_column"] = rounded(model.position)
            self.previewed = i + 1
        self.column = rounded((self.preview or self.confirmed).position)

    def summary(self, report):
        provisional = [e for e in self.inputs if "provisional_column" in e]
        changes = [abs(e["live_column"] - e["provisional_column"]) for e in provisional]
        return {
            "column": self.column, "error": report["actual_column"] - self.column,
            "pause_column": self.pause_column, "matches_replay": self.column == report["dynamic_column"],
            "provisional_events": len(provisional), "corrected_events": sum(bool(d) for d in changes),
            "max_correction": max(changes, default=0),
        }


class DynamicNavigation(Navigation):
    """Use the live estimate for guidance without recording a trial or its history."""

    def __init__(self, start, columns, calibration, *, resume_on_focus=False, dynamic_compensation=True):
        super().__init__(start, columns, calibration, resume_on_focus=resume_on_focus)
        self.dynamic_compensation = dynamic_compensation
        self.frame_capture = None
        self.live = None
        self.reset_direction = True
        self.pending_since = None
        self.dynamic = False
        self.estimated = False

    def _start_capture(self):
        self._fallback()
        self.close()
        try:
            self.frame_capture = FrameCapture()
        except (OSError, RuntimeError):
            # Even a failure to create the worker must leave raw navigation usable.
            self.frame_capture = None

    def focus_changed(self, in_game):
        before = self.state
        super().focus_changed(in_game)
        if self.dynamic_compensation and self.state == "active" and before != "active" and self.calibration.ready:
            self.reset_direction = True
            if self.frame_capture is None or self.frame_capture.done.is_set():
                self._start_capture()

    def receive(self, event):
        self.focus_changed(event.in_game)
        if self.state != "active" or not event.delta:
            return
        if self.frame_capture is None or self.frame_capture.error:
            self._fallback()
            self.estimated = False
            self.add(event.delta)
            return
        if self.live is None:
            self.live = LiveDynamic(self.start, self.columns, self.calibration, keep_history=False)
            self.live.confirmed.position = self.position
            self.live.confirmed.wheel = copy(self.wheel)
        self.live.inputs.append(dict(delta=event.delta, received_at=event.received_at,
                                     reset_direction=self.reset_direction))
        self.reset_direction = False

    def _raw_tail(self):
        # Keep closed intervals, even if the collector dies after a long fast scroll.
        live = self.live
        model = copy(live.confirmed)
        model.wheel = copy(live.confirmed.wheel)
        model.focus_changed(True)
        for entry in live.inputs:
            model.add(entry["delta"])
        return model

    def _fallback(self):
        if self.live:
            if self.live.inputs:
                self.estimated = False
            model = self._raw_tail()
            self.position, self.wheel = model.position, model.wheel
        self.live = self.pending_since = None
        self.dynamic = False

    def refresh_live(self, wake=None):
        capture = self.frame_capture
        if capture is None:
            return
        live = self.live
        if live and live.pending:
            capture.wake = wake
        frames = capture.frames()
        done = capture.done.is_set()
        if live and live.pending:
            before = len(live.inputs)
            live.update(frames)
            if self.pending_since is None or len(live.inputs) < before:
                self.pending_since = monotonic()
            timeout = live.pending and monotonic() - self.pending_since > MAX_FRAME_NS / 1e9
            if live.invalid or timeout or (live.pending and (done or capture.error)):
                self._fallback()
            else:
                model = live.preview or live.confirmed
                if live.pending and live.column is None:
                    model = self._raw_tail()
                self.estimated = live.column is not None
                self.position, self.wheel = model.position, copy(model.wheel)
                if not live.pending:
                    self.pending_since = None
        if not self.live or not self.live.pending:
            capture.wake = None
        self.dynamic = bool(not capture.error and not done and len(frames) >= 2
                            and 0 < frames[-1] - frames[-2] <= MAX_FRAME_NS
                            and monotonic() - frames[-1] / 1e9 <= MAX_FRAME_NS / 1e9
                            and (not live or (live.column is not None and not live.invalid)))
        if self.state == "paused" and not (self.live and self.live.pending):
            self.close()
        elif done and not capture.error and self.state == "active" and monotonic() - capture.started >= CAPTURE_SECONDS:
            # A single collector times out after 120 seconds. Start a new trace at
            # the current position, without resetting the user's route.
            self._start_capture()

    def remaining(self, target):
        # Losing the source while idle must not change an already displayed arrival.
        if self.estimated and rounded(self.position) == target:
            return Fraction(0)
        return super().remaining(target)

    def close(self):
        if self.frame_capture is not None:
            self.frame_capture.wake = None
            self.frame_capture.close()
            self.frame_capture = None
        self.live = self.pending_since = None
        self.dynamic = False
