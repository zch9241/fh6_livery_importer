import os
import struct
import tempfile
import unittest
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from threading import get_ident
from unittest.mock import Mock, patch

from livery_paths import describe_save
from wheel_navigator_model import (
    Calibration, Capture, Catalogue, Livery, Measurement, Navigation, WheelCounter, use_end_route,
)


def livery(column):
    return Livery(f"Livery_0001_{column:014}", 1, column, 1)


def header(name, author):
    def field(text):
        data = text.encode("utf-16le")
        return struct.pack("<I", len(data) // 2) + data

    # A damaged trailer still leaves the display name and author readable.
    return struct.pack("<I", 7) + field(name) + field("") + bytes(28) + field(author)


def calibrated():
    return Calibration([
        Measurement("direction", "a", 10, "b", 13, -120),
        Measurement("wheel", "a", 10, "b", 12, -120),
        Measurement("wheel", "b", 12, "a", 10, 120),
    ])


class CatalogueTests(unittest.TestCase):
    def test_four_search_fields_duplicates_and_missing_metadata_keep_layout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "ContainersRoot"
            root.mkdir()
            names = ["Livery_0123_20260501000001", "Livery_0123_20260501000002", "Livery_1234_20260501000001"]
            for name in names[:2]:
                directory = root / name
                directory.mkdir()
                (directory / "header").write_bytes(header("Supernova", "PlayerOne"))
            (root / f"{names[2]}.header").write_bytes(b"bad data")
            (root / f"{names[2]}.bigThumb.webp").write_bytes(b"image part")
            cars = Path(temporary) / "cars.json"
            cars.write_text('{"fh6":{"123":"Nissan GT"}}', encoding="utf-8")
            location = describe_save(root, copy=True)
            catalogue = Catalogue.load(location, cars)
            for query, field in (("0123", "车辆 ID"), ("nissan", "车型"), ("NOVA", "涂装名"), ("player", "作者")):
                matches = catalogue.search(query, field)
                self.assertEqual([entry.key for entry in matches], names[:2])
                self.assertEqual([(entry.row, entry.column) for entry in matches], [(1, 1), (2, 1)])
            self.assertFalse(catalogue.search("12", "车辆 ID"))
            self.assertFalse(catalogue.search("12", "全部字段"))
            self.assertFalse(catalogue.search("Nova", "涂装名", "different", "作者"))
            self.assertEqual(len(catalogue.search("123", "车辆 ID", "One", "作者")), 2)
            self.assertEqual(catalogue.columns, 2)
            self.assertNotIn((2, 2), catalogue.positions)
            missing = catalogue.positions[1, 2]
            self.assertEqual(missing.car_id, 1234)
            self.assertTrue(missing.metadata_error)
            self.assertTrue(missing.thumbnail.is_file())
            self.assertEqual(list(catalogue.neighbours(2)), [1, 2])
            without_cars = Catalogue.load(location, cars.with_suffix(".missing"))
            self.assertTrue(without_cars.warning)
            self.assertEqual([entry.key for entry in without_cars.search("player", "作者")], names[:2])

    def test_empty_save(self):
        self.enterContext(patch("livery_metadata.online_car_names", return_value={}))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "ContainersRoot"
            root.mkdir()
            catalogue = Catalogue.load(describe_save(root, copy=True), None)
            self.assertEqual((catalogue.columns, catalogue.search("", "全部字段")), (0, []))


class RouteTests(unittest.TestCase):
    def test_shortest_by_notches_ties_and_end_screen(self):
        self.assertFalse(use_end_route(1, 1))
        self.assertFalse(use_end_route(1, 11))
        self.assertFalse(use_end_route(6, 11))
        self.assertTrue(use_end_route(7, 11))
        self.assertTrue(use_end_route(379, 379))
        self.assertTrue(use_end_route(330, 379))
        run = Navigation(livery(379), 379, calibrated())
        self.assertEqual(run.remaining(379), 0)
        self.assertEqual(run.remaining(330), -49)

    def test_single_column_clamps_both_scroll_directions(self):
        run = Navigation(livery(1), 1, calibrated())
        run.focus_changed(True)
        run.add(240)
        run.add(-240)
        self.assertEqual((run.position, run.remaining(1), run.wheel.ticks), (1, 0, 0))

    def test_high_precision_signed_and_multiple_notches(self):
        counter = WheelCounter()
        self.assertEqual([counter.add(30) for _ in range(4)], [0, 0, 0, 1])
        self.assertEqual(counter.add(-240), -2)
        self.assertEqual(counter.ticks, -1)
        self.assertEqual(counter.add(60), 0)
        self.assertEqual(counter.add(-30), 0)
        self.assertEqual(counter.remainder, 30)

    def test_clamping_reverse_overshoot_and_reanchor(self):
        calibration = calibrated()
        run = Navigation(livery(8), 9, calibration)
        run.focus_changed(True)
        run.add(-150)
        self.assertEqual((run.position, run.wheel.remainder), (9, 0))
        run.add(-1170)
        self.assertEqual((run.position, run.wheel.remainder), (9, 0))
        run.add(30)
        run.add(-60)
        self.assertEqual((run.position, run.wheel.remainder), (9, 0))
        run.add(120)
        self.assertEqual(run.position, 7)
        self.assertLess(run.remaining(6), 0)
        run.add(120)
        self.assertGreater(run.remaining(6), 0)
        run.add(1200)
        run.add(60)
        run.add(-120)
        self.assertEqual(run.position, 3)
        corrected = Navigation(livery(5), 9, calibration)
        self.assertEqual((corrected.position, corrected.wheel.ticks, corrected.wheel.remainder), (5, 0, 0))

    def test_focus_requires_arming_and_stays_paused_after_leaving_game(self):
        run = Navigation(livery(1), 12, calibrated())
        run.add(-120)
        self.assertEqual(run.position, 1)
        run.focus_changed(True)
        run.add(-120)
        run.focus_changed(False)
        run.add(-120)
        run.focus_changed(True)
        run.add(-120)
        self.assertEqual((run.position, run.state), (3, "paused"))


class CalibrationTests(unittest.TestCase):
    def test_two_matching_ratios_work_in_the_same_or_opposite_directions(self):
        first = Measurement("wheel", "a", 10, "b", 17, -360)
        for second in (
            Measurement("wheel", "a", 10, "c", 24, -720),
            Measurement("wheel", "c", 24, "a", 10, 720),
        ):
            with self.subTest(delta=second.delta):
                calibration = Calibration([Measurement("direction", "a", 10, "b", 13, -120)])
                calibration.add(first)
                self.assertEqual(calibration.measurement_count, 1)
                self.assertIsNone(calibration.ratio)
                calibration.add(second)
                self.assertTrue(calibration.ready)
                self.assertEqual(calibration.ratio, Fraction(7, 3))
                run = Navigation(livery(10), 30, calibration)
                run.focus_changed(True)
                run.add(-120)
                self.assertEqual(run.position, Fraction(37, 3))
                run.add(120)
                self.assertEqual(run.position, 10)

    def test_different_ratios_require_a_new_pair(self):
        calibration = Calibration()
        calibration.add(Measurement("direction", "a", 10, "b", 13, -120))
        calibration.add(Measurement("wheel", "a", 10, "b", 16, -360))
        calibration.add(Measurement("wheel", "a", 10, "c", 17, -360))
        self.assertTrue(calibration.needs_retry)
        self.assertIsNone(calibration.ratio)
        self.assertEqual(calibration.measurement_count, 0)
        self.assertEqual(len(calibration.samples), 3)
        calibration = Calibration(calibration.samples)
        self.assertTrue(calibration.needs_retry)
        calibration.add(Measurement("wheel", "c", 17, "a", 10, 360))
        self.assertIsNone(calibration.ratio)
        calibration.add(Measurement("wheel", "a", 10, "c", 24, -720))
        self.assertEqual(calibration.ratio, Fraction(7, 3))

    def test_preexisting_consistent_pair_and_optional_checks_are_loaded(self):
        direction, first, second = calibrated().samples
        samples = [
            asdict(direction),
            {**asdict(first), "kind": "slow"},
            {**asdict(second), "kind": "slow"},
            {**asdict(first), "kind": "fast"},
        ]
        calibration = Calibration([Measurement.from_record(item) for item in samples])
        self.assertEqual(calibration.ratio, 2)
        self.assertEqual(calibration.measurement_count, 2)
        self.assertEqual(len(calibration.samples), 4)
        self.assertTrue(calibration.samples[-1].legacy)

    def test_historical_average_samples_remain_visible_without_counting_toward_new_pair(self):
        direction, first, second = calibrated().samples
        old_samples = [
            asdict(direction),
            {**asdict(first), "kind": "slow"},
            {**asdict(second), "kind": "slow"},
            {**asdict(first), "kind": "fast"},
        ]
        for sample in old_samples:
            del sample["legacy"]
        calibration = Calibration([Measurement.from_record(item) for item in old_samples])
        self.assertEqual((len(calibration.samples), calibration.measurement_count, calibration.down_direction), (4, 0, 1))
        self.assertIsNone(calibration.ratio)
        calibration.add(first)
        calibration.add(second)
        self.assertEqual(calibration.ratio, 2)

    def test_capture_rejects_reversal_and_boundary(self):
        capture = Capture(livery(10), "wheel")
        capture.focus_changed(True)
        capture.add(-240)
        capture.focus_changed(False)
        capture.add(120)
        self.assertEqual(capture.finish(livery(14), 20).delta, -240)
        with self.assertRaises(ValueError):
            capture.finish(livery(20), 20)
        capture = Capture(livery(10), "wheel")
        capture.focus_changed(True)
        capture.add(-240)
        capture.add(30)
        capture.focus_changed(False)
        with self.assertRaises(ValueError):
            capture.finish(livery(14), 20)

@unittest.skipUnless(os.name == "nt", "requires Windows")
class Win32Tests(unittest.TestCase):
    def test_standalone_shortcuts_confirm_reset_and_end_current_route(self):
        from wheel_navigator_overlay import Overlay

        overlay = Overlay.__new__(Overlay)
        overlay.session, overlay.completion = "standalone", None
        overlay.invalid = ""
        overlay.capture = None
        overlay.origin, overlay.target = livery(1), livery(290)
        overlay.columns, overlay.from_first = 300, True
        overlay.calibration = calibrated()
        overlay.visible = True
        overlay.root, overlay.window = Mock(), Mock()
        overlay.title, overlay.text, overlay.help = Mock(), Mock(), Mock()
        overlay.wheel = Mock(error=None)
        overlay.wheel.pending_events.return_value = ()
        overlay.wheel.in_game.return_value = True
        overlay.wheel.shortcuts.return_value = set()
        overlay.restart()
        status = {"action": "status", "session": "standalone"}
        self.assertTrue(overlay.handle(status)["waiting_end"])
        with patch("wheel_navigator_overlay.record_location_completion") as mark:
            overlay.wheel.shortcuts.return_value = {0x70}
            overlay.poll()
            self.assertFalse(overlay.handle(status)["waiting_end"])
            self.assertEqual(overlay.run.position, 300)

            overlay.wheel.shortcuts.return_value = {0x71}
            overlay.poll()
            self.assertFalse(overlay.handle(status)["waiting_end"])
            self.assertEqual(overlay.target.column, 290)
            self.assertEqual(overlay.run.position, 1)
            self.assertEqual(overlay.run.state, "active")
            overlay.text.set.assert_called_with("滚轮向下滚 145 格（向列表末端）")

            overlay.wheel.shortcuts.return_value = {0x72}
            overlay.poll()
            self.assertEqual(overlay.handle(status), {"active": False})
            overlay.window.withdraw.assert_called_once()
            mark.assert_not_called()

    def test_batch_shortcut_finishes_current_route_and_records_it_once(self):
        from wheel_navigator_overlay import Overlay
        from wheel_navigator_service import read_location_completions

        scope = "c" * 64
        overlay = Overlay.__new__(Overlay)
        overlay.session, overlay.completion = "session", {"scope": scope, "key": "target"}
        overlay.in_game = overlay.visible = True
        overlay.keys = {0x72}
        overlay.invalid = ""
        overlay.capture = None
        overlay.origin, overlay.target = livery(1), livery(117)
        overlay.calibration = calibrated()
        overlay.run = Navigation(overlay.origin, 300, overlay.calibration)
        overlay.waiting_end = False
        overlay.check_at, overlay.notice_until = float("inf"), 0
        overlay.root, overlay.window = Mock(), Mock()
        overlay.title, overlay.text, overlay.help = Mock(), Mock(), Mock()
        overlay.wheel = Mock(error=None)
        overlay.wheel.pending_events.return_value = ()
        overlay.wheel.in_game.return_value = True
        overlay.wheel.shortcuts.side_effect = [{0x72}, set(), {0x72}]
        self.assertEqual(overlay.instruction(), "滚轮向下滚 58 格（向列表末端）")
        with (tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"LOCALAPPDATA": directory})):
            overlay.poll()
            self.assertEqual(read_location_completions(scope), {})
            overlay.poll()
            overlay.poll()
            self.assertEqual(read_location_completions(scope), {"target": "session"})
        self.assertFalse(overlay.session)
        overlay.window.withdraw.assert_called_once()
        overlay.root.quit.assert_not_called()

    def test_only_signed_vertical_mouse_input(self):
        from wheel_navigator_win import RawMouseInput

        raw = RawMouseInput()
        raw.mouse.button_word = ((-240 & 0xFFFF) << 16) | 0x0400
        self.assertEqual(raw.wheel_delta(), -240)
        raw.mouse.button_word = (30 << 16) | 0x0400
        self.assertEqual(raw.wheel_delta(), 30)
        raw.mouse.button_word = (30 << 16) | 0x0800
        self.assertEqual(raw.wheel_delta(), 0)
        raw.header.kind = 1
        raw.mouse.button_word = (30 << 16) | 0x0400
        self.assertEqual(raw.wheel_delta(), 0)

    def test_native_input_is_dispatched_and_released_on_worker_thread(self):
        from wheel_navigator_win import WM_INPUT, WM_STOP_LISTENING, WindowsWheel

        test_message = WM_STOP_LISTENING + 1
        receive = WindowsWheel.message
        dispatch_threads = []

        def dispatch(listener, hwnd, message, wparam, lparam):
            if message == test_message:
                return receive(listener, hwnd, WM_INPUT, 1, 0)
            return receive(listener, hwnd, message, wparam, lparam)

        def test_delta(_listener, raw_handle):
            if raw_handle == 0:
                dispatch_threads.append(get_ident())
                return -240
            return 0

        with (patch.object(WindowsWheel, "is_game_window", return_value=True),
              patch.object(WindowsWheel, "message", dispatch),
              patch.object(WindowsWheel, "read_delta", test_delta)):
            listener = WindowsWheel()
            try:
                self.assertTrue(listener.events.get(timeout=3).in_game)
                self.assertTrue(listener.post_message(listener.window, test_message, 0, 0))
                event = listener.events.get(timeout=3)
                self.assertEqual((event.in_game, event.delta), (True, -240))
                self.assertEqual(dispatch_threads, [listener.thread.ident])
                self.assertNotEqual(listener.thread.ident, get_ident())
            finally:
                listener.close()
            listener.close()
            self.assertFalse(listener.thread.is_alive())
            self.assertFalse(listener.registered)
            self.assertIsNone(listener.window)
            self.assertIsNone(listener.hook)
