import hashlib
import json
import os
import struct
import tempfile
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

from livery_paths import describe_save
from wheel_dynamic import DynamicNavigation
from wheel_trial import WheelTrial, infer_fps, suggestions, summarize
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

class FrameCaptureTests(unittest.TestCase):
    def setUp(self):
        import wheel_frames as frames

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tools = root / "tools"
        tools.mkdir()
        self.fast = tools / frames.TRIAL_EXE
        self.official = tools / frames.EXE
        self.fast.write_bytes(b"trial")
        self.official.write_bytes(b"official")
        collectors = [(name, hashlib.sha256((tools / name).read_bytes()).hexdigest(), interval)
                      for name, _, interval in frames.COLLECTORS]
        self.enterContext(patch("wheel_frames.COLLECTORS", collectors))
        self.enterContext(patch("wheel_frames.app_data_root", return_value=root))
        self.enterContext(patch("wheel_frames.os", SimpleNamespace(name="nt")))
        self.enterContext(patch("wheel_frames.game_pid", return_value=42))
        self.enterContext(patch("wheel_frames.qpc_clock", return_value=(10**6, 100)))
        self.enterContext(patch("wheel_frames.subprocess.CREATE_NO_WINDOW", 0, create=True))
        self.launch = self.enterContext(patch("wheel_frames.subprocess.Popen"))
        process = self.launch.return_value.__enter__.return_value
        process.poll.return_value = 0
        process.stdout = [
            b"ProcessID,SwapChainAddress,TimeInQPC\n",
            b"41,other,5000\n", b"42,small,7000\n",
            b"42,main,10000\n", b"42,main,20000\n", b"42,main,30000\n", b"42,main,40000\n",
        ]

    def run_capture(self):
        from wheel_frames import FrameCapture
        with patch("wheel_frames.monotonic_ns", side_effect=[
            80_000_100, 81_000_100, 82_000_100, 83_000_100, 84_000_100,
        ]):
            capture = FrameCapture()
            self.assertTrue(capture.done.wait(2))
        return capture

    def test_preferred_collector_records_only_replayed_frame_ages(self):
        capture = self.run_capture()
        self.assertFalse(capture.error)
        command = self.launch.call_args.args[0]
        self.assertEqual(command[0], str(self.fast))
        self.assertEqual(command[1:5], ["--process_id", "42", "--session_name", capture.name])
        self.assertIn("--qpc_time", command)
        self.assertEqual(capture.frames(), [10_000_100, 20_000_100, 30_000_100, 40_000_100])
        self.assertEqual(set(capture.chains), {"small", "main"})
        self.assertEqual(capture.delivery_stats(1, 2), {
            "collector": self.fast.name, "flush_ms": 4, "samples": 2,
            "first_index": 1, "delays_ns": [62_000_000, 53_000_000],
            "p50_ms": 57.5, "p95_ms": 62, "max_ms": 62,
        })

    def test_portable_prefers_embedded_digest_and_rejects_replaced_collector(self):
        bundle = self.fast.parent.parent / "portable"
        bundled = bundle / "tools" / self.fast.name
        bundled.parent.mkdir(parents=True)
        bundled.write_bytes(b"bundled")
        frozen = SimpleNamespace(frozen=True, _fh6_presentmon_sha256=hashlib.sha256(b"bundled").hexdigest())
        with patch("wheel_frames.PROJECT_ROOT", bundle), patch("wheel_frames.sys", frozen):
            self.assertFalse(self.run_capture().error)
            self.assertEqual(self.launch.call_args.args[0][0], str(bundled))
            bundled.write_bytes(b"changed")
            self.assertFalse(self.run_capture().error)
            self.assertEqual(self.launch.call_args.args[0][0], str(self.fast))

    def test_bad_trial_file_falls_back_only_to_verified_official(self):
        self.fast.write_bytes(b"modified")
        capture = self.run_capture()
        self.assertFalse(capture.error)
        self.assertEqual((capture.collector, capture.flush_ms), (self.official.name, 10))
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(self.launch.call_args.args[0][0], str(self.official))
        self.official.write_bytes(b"modified")
        self.launch.reset_mock()
        self.assertIn("校验失败", self.run_capture().error)
        self.launch.assert_not_called()

    def test_launch_failure_retries_official_without_mixing_sessions(self):
        self.launch.side_effect = [OSError("launch failed"), self.launch.return_value]
        capture = self.run_capture()
        self.assertFalse(capture.error)
        self.assertEqual(capture.collector, self.official.name)
        self.assertEqual([call.args[0][0] for call in self.launch.call_args_list],
                         [str(self.fast), str(self.official)])

    def test_partial_capture_does_not_restart(self):
        self.launch.return_value.__enter__.return_value.stdout.append(b"42,main,bad\n")
        self.assertTrue(self.run_capture().error)
        self.assertEqual(self.launch.call_count, 1)

    def test_no_frames_on_early_exit_retries_official(self):
        self.launch.return_value.__enter__.return_value.stdout = []
        self.assertIn("未收到帧数据", self.run_capture().error)
        self.assertEqual([call.args[0][0] for call in self.launch.call_args_list],
                         [str(self.fast), str(self.official)])


class DynamicNavigationTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("wheel_dynamic.monotonic", return_value=.020))
        self.factory = self.enterContext(patch("wheel_dynamic.FrameCapture"))
        self.source = self.factory.return_value
        self.source.error = ""
        self.source.done.is_set.return_value = False
        self.source.started = 0
        self.frames = [0, 10_000_000]
        self.source.frames.return_value = self.frames
        self.wake = Event()
        self.run = DynamicNavigation(livery(10), 60, calibrated(), resume_on_focus=True)
        self.addCleanup(self.run.close)

    def send(self, ms, delta=-120, in_game=True):
        self.run.receive(SimpleNamespace(received_at=ms/1000, delta=delta, in_game=in_game))
        self.run.refresh_live(self.wake)

    def test_preview_then_correct_arrival_and_discard_confirmed_events(self):
        self.send(11)
        self.send(19)
        self.assertTrue(self.run.dynamic)
        self.assertEqual(self.run.position, Fraction(68, 5))
        self.assertIs(self.source.wake, self.wake)
        self.frames.append(30_000_000)
        self.run.refresh_live(self.wake)
        self.assertEqual(self.run.position, Fraction(64, 5))
        self.assertEqual(self.run.remaining(13), 0)
        self.assertIsNone(self.source.wake)
        self.assertEqual(self.run.live.inputs, [])
        self.send(21, 120)
        self.assertEqual(self.run.position, Fraction(54, 5))
        self.assertEqual(self.run.wheel.ticks, -1)

    def test_missing_frames_then_recovery_and_collector_failure_preserve_anchor(self):
        self.frames.clear()
        self.send(11)
        self.send(19)
        self.assertFalse(self.run.dynamic)
        self.assertEqual(self.run.position, 14)
        self.frames.extend([10_000_000, 30_000_000])
        self.run.refresh_live()
        self.assertEqual(self.run.position, Fraction(64, 5))
        self.source.error = "unavailable"
        self.send(20)
        self.assertFalse(self.run.dynamic)
        self.assertEqual(self.run.position, Fraction(74, 5))
        self.assertEqual(self.run.wheel.ticks, -3)
        self.assertIsNone(self.run.live)

    def test_bad_interval_and_stalled_tail_only_revert_unconfirmed_notches(self):
        self.send(1)
        self.send(6)
        self.assertEqual(self.run.position, 13)
        self.send(11)
        self.assertEqual(self.run.position, 14)
        self.frames.append(310_000_000)
        self.run.refresh_live()
        self.assertFalse(self.run.dynamic)
        self.assertEqual(self.run.position, 15)
        self.frames.append(320_000_000)
        self.send(313)
        self.send(316)
        self.send(321)
        self.assertEqual(self.run.position, Fraction(93, 5))
        self.clock.return_value = .6
        self.run.refresh_live()
        self.assertEqual(self.run.position, Fraction(98, 5))
        self.assertFalse(self.run.dynamic)
        self.assertIsNone(self.source.wake)
        self.frames.append(330_000_000)
        self.run.refresh_live()
        self.assertEqual(self.run.position, Fraction(98, 5))

    def test_focus_pause_allows_tail_then_resumes_without_cross_focus_weight(self):
        self.send(11)
        self.send(19)
        self.send(20, 0, False)
        self.assertEqual(self.run.state, "paused")
        self.frames.append(30_000_000)
        self.run.refresh_live()
        self.assertEqual(self.run.position, Fraction(64, 5))
        self.source.close.assert_called_once()
        self.send(21, 120, False)
        self.send(22)
        self.assertEqual(self.run.position, Fraction(74, 5))
        self.assertEqual(self.factory.call_count, 2)

    def test_swap_chain_and_renewal_keep_fractional_position_and_wheel_remainder(self):
        self.send(1)
        self.send(6)
        self.send(7, -60)
        self.source.frames.return_value = [5_000_000, 25_000_000]
        self.send(9, -60)
        self.assertEqual((self.run.position, self.run.wheel.remainder), (15, 0))
        self.send(11, -240)
        self.assertEqual(self.run.position, 19)
        self.send(12)
        self.send(17)
        self.assertEqual(self.run.position, Fraction(43, 2))
        self.clock.return_value = 121
        self.source.done.is_set.return_value = True
        self.run.refresh_live()
        self.assertEqual(self.factory.call_count, 2)
        self.source.close.assert_called_once()
        self.assertEqual(self.run.position, Fraction(43, 2))
        self.assertEqual(self.run.wheel.ticks, -7)

    def test_no_collector_for_uncalibrated_or_waiting_session(self):
        self.run.focus_changed(False)
        other = DynamicNavigation(livery(10), 60, Calibration())
        other.receive(SimpleNamespace(received_at=.1, delta=-120, in_game=True))
        self.assertEqual((other.position, other.wheel.ticks), (10, -1))
        self.factory.assert_not_called()

    def test_worker_start_failure_cannot_block_raw_navigation(self):
        self.factory.side_effect = OSError("unavailable")
        self.send(1)
        self.send(3)
        self.factory.assert_called_once()
        self.assertFalse(self.run.dynamic)
        self.assertEqual(self.run.position, 14)

    def test_idle_frame_loss_does_not_change_an_arrival(self):
        self.send(1)
        self.send(5)
        self.assertEqual(self.run.position, Fraction(64, 5))
        self.assertEqual(self.run.remaining(13), 0)
        self.clock.return_value = 1
        self.run.refresh_live()
        self.assertFalse(self.run.dynamic)
        self.assertEqual(self.run.remaining(13), 0)

    def test_multiple_queued_notches_do_not_reapply_a_confirmed_prefix(self):
        for ms in (1, 6, 12, 18):
            self.run.receive(SimpleNamespace(received_at=ms/1000, delta=-120, in_game=True))
        self.run.refresh_live()
        self.assertEqual(self.run.position, Fraction(77, 5))
        self.assertEqual(len(self.run.live.inputs), 2)
        self.frames.append(30_000_000)
        self.run.refresh_live()
        self.assertEqual(self.run.position, Fraction(71, 5))
        self.assertEqual((self.run.wheel.ticks, self.run.live.inputs), (-4, []))


class LiveTrialTests(unittest.TestCase):
    def setUp(self):
        self.frames = [0, 10_000_000]
        self.capture = self.enterContext(patch("wheel_trial.FrameCapture")).return_value
        self.capture.frames.return_value = self.frames
        self.capture.chains = {"main": self.frames}
        self.capture.error = ""
        self.capture.done.is_set.return_value = False
        self.capture.delivery_stats.return_value = {}
        self.trial = WheelTrial(livery(10), 60, calibrated(), dict(
            condition="fast", mode="ratchet", frames=True, effective_fps=100))
        self.addCleanup(self.trial.close)

    def send(self, ms, delta=-120, delay=.001):
        event = SimpleNamespace(received_at=ms/1000, delta=delta, in_game=bool(delta))
        self.trial.receive(event, ms/1000 + delay)
        self.trial.refresh_live()

    def test_preview_then_correct_without_further_input(self):
        self.send(11)
        self.send(19)
        live = self.trial.live
        self.assertTrue(live.pending)
        self.assertEqual((live.column, live.confirmed.wheel.ticks), (14, 0))
        self.trial.refresh_live()
        self.assertEqual(live.column, 14)
        self.frames.append(30_000_000)
        self.trial.refresh_live()
        self.assertFalse(live.pending)
        self.assertEqual((live.column, live.confirmed.wheel.ticks), (13, -2))
        self.assertEqual(self.trial.position, 14)
        self.assertEqual(self.trial.events[1]["provisional_column"], 14)
        self.assertEqual(self.trial.events[1]["live_column"], 13)
        self.send(40, 0)
        report = self.trial.report(livery(13))
        self.assertEqual(report["compensated_column"], 14)
        self.assertEqual(report["dynamic_column"], 13)
        self.assertEqual(report["live_dynamic"], dict(
            column=13, error=0, pause_column=13, matches_replay=True,
            provisional_events=2, corrected_events=1, max_correction=1))

    def test_correct_after_focus_loss_never_accepts_later_input(self):
        self.send(11)
        self.send(19, delay=.055)
        self.send(20, 0)
        self.send(21)
        self.assertEqual(self.trial.live.pause_column, 14)
        self.frames.append(30_000_000)
        report = self.trial.report(livery(13))
        self.assertEqual(len(report["events"]), 3)
        self.assertEqual(report["live_dynamic"]["column"], 13)
        self.assertEqual(report["input_queue"], {
            "samples": 2, "p50_ms": 28, "p95_ms": 55, "max_ms": 55, "over_50_ms": 1})
        self.capture.finish.assert_called_once_with(19_000_000)

    def test_partial_batches_preserve_remainder_direction_and_exact_boundary(self):
        self.send(2)
        self.send(10)
        self.assertEqual(self.trial.live.cursor, 1)
        self.send(13, 60)
        self.send(15, 60)
        self.send(16, 120)
        self.send(32, -240)
        self.frames.extend([15_000_000, 30_000_000])
        self.trial.refresh_live()
        self.assertEqual(self.trial.live.cursor, 5)
        self.assertTrue(self.trial.live.pending)
        self.frames.append(40_000_000)
        self.send(44, 0)
        report = self.trial.report(livery(12))
        self.assertTrue(report["live_dynamic"]["matches_replay"])
        self.assertEqual(self.trial.live.confirmed.wheel.remainder, 0)
        self.assertEqual(self.trial.live.confirmed.wheel.ticks, -2)

    def test_bad_frames_hide_live_prediction_and_new_primary_replays(self):
        self.send(11)
        self.send(19)
        self.frames.append(10_000_000)
        self.trial.refresh_live()
        self.assertTrue(self.trial.live.invalid)
        self.assertIsNone(self.trial.live.column)
        self.capture.frames.return_value = [0, 10_000_000, 30_000_000, 40_000_000]
        self.trial.refresh_live()
        self.assertFalse(self.trial.live.invalid)
        self.assertEqual(self.trial.live.column, 13)
        self.assertEqual(self.trial.live.confirmed.wheel.ticks, -2)

    def test_frame_gap_between_bursts_disables_estimate_only(self):
        self.send(5)
        self.frames.extend([300_000_000, 310_000_000])
        self.send(305)
        self.assertTrue(self.trial.live.invalid)
        self.assertIsNone(self.trial.live.column)
        self.send(308, 0)
        report = self.trial.report(livery(14))
        self.assertIn("frame_error", report)
        self.assertNotIn("live_dynamic", report)
        self.assertEqual((report["estimated_column"], report["compensated_column"]), (14, 14))

    def test_delayed_initial_frames_and_stalled_stream(self):
        self.frames.clear()
        self.send(1)
        self.assertIsNone(self.trial.live.column)
        self.frames.extend([0, 10_000_000])
        self.trial.refresh_live()
        self.assertEqual(self.trial.live.column, 12)
        self.send(300)
        self.assertIsNone(self.trial.live.column)
        self.frames.extend(range(20_000_000, 320_000_000, 10_000_000))
        self.trial.refresh_live()
        self.assertEqual(self.trial.live.column, 14)


class TrialTests(unittest.TestCase):
    options = {"condition": "reverse", "mode": "ratchet", "fps": 60}

    def frame_trial(self, times, **options):
        with patch("wheel_trial.FrameCapture") as factory:
            capture = factory.return_value
            capture.error = ""
            capture.chains = {"one": []}
            capture.frames.return_value = [0, 10_000_000, 30_000_000, 40_000_000]
            capture.delivery_stats.return_value = {"samples": 3, "p95_ms": 123.0}
            trial = WheelTrial(livery(10), 60, calibrated(), dict(self.options, frames=True, **options))
        for ms, delta in times:
            trial.receive(Mock(received_at=ms / 1000, delta=delta, in_game=True), 1)
        trial.receive(Mock(received_at=.05, delta=0, in_game=False), 1)
        capture.finish.assert_called_once_with(times[-1][0] * 1_000_000)
        return trial, capture

    def test_four_way_replay_uses_frame_intervals_not_delivery_time(self):
        trial, capture = self.frame_trial([(1,-120), (9,-120), (10,-120), (20,-120), (29,-120)])
        report = trial.report(livery(14))
        self.assertEqual((report["estimated_column"], report["compensated_column"],
                          report["dynamic_column"], report["merged_column"]), (20, 16, 16, 14))
        self.assertTrue(report["auto_fixed"])
        capture.delivery_stats.assert_called_once_with(0, 2)
        self.assertEqual(report["frame_delivery"], {"samples": 3, "p95_ms": 123.0})
        self.assertEqual((report["measured_fps"], report["effective_fps"]), (66.67, 67))
        group, = summarize([report])["groups"]
        self.assertEqual((group["mae"], group["dynamic_mae"], group["merged_mae"]), (6,2,0))
        trial.close()
        capture.close.assert_called_once()

    def test_frame_reversal_precision_and_fixed_override(self):
        trial, _ = self.frame_trial([(1,-120), (2,120), (3,60), (4,60), (5,-240)], effective_fps=90)
        report = trial.report(livery(12))
        self.assertEqual(report["effective_fps"], 90)
        self.assertNotIn("auto_fixed", report)
        self.assertEqual((report["dynamic_column"], report["merged_column"]), (12,12))

    def test_offline_replay_needs_no_delivery_measurements(self):
        trial = WheelTrial(livery(10), 60, calibrated(), self.options)
        for ms in (11, 12, 21):
            trial.receive(Mock(received_at=ms / 1000, delta=-120, in_game=True), 1)
        trial.receive(Mock(received_at=.04, delta=0, in_game=False), 1)
        report = trial.report(livery(14))
        report["frames_ns"] = [0, 10_000_000, 20_000_000, 30_000_000]
        self.assertEqual(trial.compare_frames(report), (1, 3))
        self.assertEqual(report["merged_column"], 14)
        self.assertNotIn("frame_delivery", report)

    def test_frame_gaps_errors_and_timeout_preserve_wheel_results(self):
        trial, capture = self.frame_trial([(1,-120),(21,-120)], effective_fps=60)
        for frames in [[], [0, 10_000_000], [0,300_000_000], [0,1,1,100_000_000]]:
            capture.frames.return_value = frames
            report = trial.report(livery(14))
            self.assertIn("frame_error", report)
            self.assertNotIn("merged_error", report)
            self.assertEqual((report["error"],report["compensated_error"]), (0,0))
        capture.error = "采集失败"
        self.assertEqual(trial.report(livery(14))["frame_error"], capture.error)
        capture.done.wait.return_value = False
        self.assertIn("超时", trial.report(livery(14))["frame_error"])

    def test_unverified_presentmon_is_not_executed(self):
        from wheel_frames import FrameCapture, EXE
        with tempfile.TemporaryDirectory() as tmp, patch("wheel_frames.app_data_root",return_value=Path(tmp)), \
                patch("wheel_frames.subprocess.Popen") as launch:
            path = Path(tmp) / "tools" / EXE
            path.parent.mkdir()
            path.write_bytes(b"invalid")
            capture = FrameCapture()
            self.assertTrue(capture.done.wait(2))
            self.assertTrue(capture.error)
            launch.assert_not_called()

    def test_paired_estimate_uses_only_consecutive_full_same_direction_notches(self):
        trial = WheelTrial(livery(10), 60, calibrated(), dict(self.options, effective_fps=100))
        def send(delta, t):
            trial.receive(Mock(received_at=t, delta=delta, in_game=bool(delta)), t+.2)
        send(-120, 1.)
        send(-120, 1.003)
        self.assertEqual(trial.comparison.position, Fraction(63, 5))
        self.assertEqual(trial.position, 14)
        send(-120, 1.2)
        send(120, 1.201)
        send(60, 1.202)
        send(60, 1.203)
        send(240, 1.204)
        send(0, 1.205)
        send(120, 1.206)
        report = trial.report(livery(7))
        self.assertEqual((report["estimated_column"], report["compensated_column"]), (8, 7))
        self.assertEqual((report["error"], report["compensated_error"]), (-1, 0))
        self.assertEqual(report["events"][-1]["compensated_column"], 7)
        group, = summarize([report])["groups"]
        self.assertEqual((group["mae"], group["compensated_mae"], group["effective_fps"]), (1, 0, 100))

    def test_old_compensation_setting_ignored_and_no_write_endpoint(self):
        from wheel_navigator_service import NavigatorPage, read_calibration, calibration_view
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.json"
            original = json.dumps(dict(calibration=[asdict(m) for m in calibrated().samples], effective_fps=100))
            path.write_text(original)
            cal = read_calibration(path)[2]
            self.assertTrue(cal.ready)
            self.assertNotIn("effective_fps", calibration_view(cal))
            page = NavigatorPage(Mock())
            location, catalogue = Mock(), Mock(revision="rev")
            page.pages["test"] = (location, catalogue)
            with patch("wheel_navigator_service.records_path", return_value=path), patch("wheel_navigator_service.account_for") as account:
                account.return_value.read_layout_snapshot.return_value = (None, "rev")
                with self.assertRaises(ValueError):
                    page.request(dict(action="compensation", effective_fps=90, page="test", revision="rev"))
            self.assertEqual(path.read_text(), original)

    def test_trial_stays_uncompensated_and_infers_rate_from_actual_endpoint(self):
        cal = calibrated()
        trial = WheelTrial(livery(10), 30, cal, dict(self.options, condition="fast"))
        for t in [0, .2, .205, .210]:
            trial.receive(Mock(received_at=t, delta=-120, in_game=True), t+.1)
        trial.receive(Mock(received_at=.3, delta=0, in_game=False), .4)
        report = trial.report(livery(16))
        self.assertNotIn("compensated_column", report)
        self.assertEqual(report["estimated_column"], 18)
        self.assertEqual(infer_fps(report), 100)
        for changes in [dict(boundary=True), dict(actual_column=18), dict(actual_column=6),
                        dict(condition="reverse"), dict(condition="slow")]:
            self.assertIsNone(infer_fps(dict(report, **changes)))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bad.json").write_text("{")
            (root / "good.json").write_text(json.dumps(report))
            (root / "other.json").write_text(json.dumps(dict(report, down_direction=-1)))
            self.assertEqual(suggestions(root, cal), [dict(fps=60, mode="ratchet", effective_fps=100,
                                                          count=1, low=100, high=100)])

    def test_focus_reversal_signed_error_and_delay(self):
        trial = WheelTrial(livery(10), 30, calibrated(), self.options)
        for i, delta in enumerate((-60, -180, 120, 0, -120)):
            trial.receive(Mock(received_at=i, delta=delta, in_game=i != 3), i + .025)
        report = trial.report(livery(11))
        self.assertEqual(report["estimated_column"], 12)
        self.assertEqual(report["error"], -1)
        self.assertEqual(trial.report(livery(14))["error"], 2)
        self.assertEqual([e["ticks"] for e in report["events"]], [0, -2, -1, -1])
        self.assertEqual(report["events"][0]["remainder"], -60)
        self.assertAlmostEqual(report["events"][2]["delay_ms"], 25)
        self.assertNotIn(trial.start.key, json.dumps(report))
        summary = summarize([report, trial.report(livery(14)), trial.report(livery(1))])
        self.assertEqual(summary["excluded_boundary"], 1)
        group, = summary["groups"]
        self.assertEqual((group["mae"], group["max_abs"], group["mean_error"]), (1.5, 2, .5))
        self.assertAlmostEqual(group["delay_p95_ms"], 25)

    def test_trial_guards_and_boundary(self):
        for invalid in [0, -1, 1001, 90.5, "75", True]:
            with self.assertRaises(ValueError):
                WheelTrial(livery(10), 30, calibrated(), dict(self.options, effective_fps=invalid))
        for settings in [None, {}, dict(self.options, fps=True), dict(self.options, mode="x")]:
            with self.assertRaises(ValueError):
                WheelTrial(livery(10), 30, calibrated(), settings)
        with self.assertRaises(ValueError):
            WheelTrial(livery(10), 30, Calibration(), self.options)
        trial = WheelTrial(livery(10), 30, calibrated(), self.options)
        trial.receive(Mock(received_at=1, delta=600, in_game=True), 1)
        with self.assertRaises(ValueError):
            trial.report(livery(2))
        trial.receive(Mock(received_at=2, delta=0, in_game=False), 2)
        self.assertTrue(trial.report(livery(2))["boundary"])


@unittest.skipUnless(os.name == "nt", "requires Windows")
class Win32Tests(unittest.TestCase):
    def trial_overlay(self):
        from wheel_navigator_overlay import Overlay

        overlay = Overlay.__new__(Overlay)
        overlay.session, overlay.invalid, overlay.revision = "example", "", "current"
        overlay.account = Mock()
        overlay.wheel = Mock(error=None)
        overlay.wheel.in_game.return_value = False
        overlay.wheel.pending_events.return_value = ()
        overlay.root = Mock()
        overlay.visible = False
        overlay.start_at = overlay.check_at = 0
        overlay.capture = WheelTrial(livery(10), 60, calibrated(), TrialTests.options)
        self.addCleanup(overlay.stop)
        return overlay

    def test_trial_scan_does_not_block_wheel_or_schedule_a_second_scan(self):
        from wheel_navigator_win import WheelEvent

        overlay = self.trial_overlay()
        entered, release = Event(), Event()
        def scan():
            entered.set()
            if not release.wait(2):
                raise TimeoutError("scan was not released")
            return Path("."), "current"

        overlay.layout_pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.addCleanup(release.set)
        overlay.account.read_layout_snapshot.side_effect = scan
        overlay.poll()
        self.assertTrue(entered.wait(1))
        overlay.wheel.pending_events.return_value = [WheelEvent(1, True, -120)]
        overlay.poll()
        self.assertEqual(overlay.capture.position, 12)
        self.assertFalse(overlay.pending_layout.done())
        overlay.account.read_layout_snapshot.assert_called_once()
        release.set()
        overlay.pending_layout.result(timeout=1)
        overlay.wheel.pending_events.return_value = ()
        overlay.poll()
        self.assertIsNone(overlay.pending_layout)
        self.assertEqual(len(overlay.capture.layout_checks), 1)
        self.assertFalse(overlay.invalid)

    def test_trial_layout_mismatch_is_sticky_and_blocks_record(self):
        overlay = self.trial_overlay()
        overlay.account.read_layout_snapshot.return_value = (Path("."), "current")
        overlay.pending_layout = Future()
        overlay.pending_layout.set_result(("changed", 1, 1.12))
        with self.assertRaisesRegex(ValueError, "已变化"), patch("wheel_navigator_overlay.write_report") as save:
            overlay.handle(dict(action="record", session="example", revision="current"))
        save.assert_not_called()
        self.assertTrue(overlay.invalid)

    def test_trial_record_checks_fresh_revision_and_discards_obsolete_scan(self):
        overlay = self.trial_overlay()
        previous = overlay.pending_layout = Future()
        previous.set_running_or_notify_cancel()
        overlay.stop()
        previous.set_result(("changed", 1, 1.1))
        self.assertIsNone(overlay.pending_layout)
        self.assertFalse(overlay.invalid)
        overlay = self.trial_overlay()
        overlay.pending_layout = Future()
        overlay.pending_layout.set_result(("current", 1, 1.1))
        overlay.account.read_layout_snapshot.return_value = (Path("."), "different")
        with patch("wheel_navigator_overlay.read_game_layout", return_value=(60, {})), \
                self.assertRaisesRegex(ValueError, "已变化"):
            overlay.handle(dict(action="record", session="example", revision="current"))
        overlay.account.read_layout_snapshot.assert_called_once()

    def test_trial_notification_wakes_on_input_and_disarms_after_correction(self):
        from wheel_navigator_win import WindowsWheel, WheelEvent

        overlay = self.trial_overlay()
        ready = Event()
        overlay.overlay_wake = Mock(ready=ready)
        wheel = WindowsWheel.__new__(WindowsWheel)
        wheel.events = Mock()
        wheel.reported_game, wheel.wake = True, ready
        wheel.publish(True, -120)
        self.assertTrue(ready.is_set())
        with patch("wheel_trial.FrameCapture") as factory:
            capture = factory.return_value
            capture.frames.return_value = [0, 10_000_000]
            capture.error = ""
            capture.done.is_set.return_value = False
            capture.status.return_value = "近期提交 100.0 FPS"
            overlay.capture = WheelTrial(livery(10), 60, calibrated(), dict(TrialTests.options, frames=True))
        overlay.wheel.pending_events.return_value = [WheelEvent(.011, True, -120), WheelEvent(.019, True, -120)]
        overlay.on_wheel_update(None)
        self.assertIs(capture.wake, ready)
        self.assertIn("动态估计第 14 列", overlay.instruction())
        overlay.wheel.pending_events.return_value = ()
        capture.frames.return_value.append(30_000_000)
        overlay.on_wheel_update(None)
        self.assertIsNone(capture.wake)
        self.assertIn("动态估计第 13 列", overlay.instruction())
        self.assertIn("原始第 14 列", overlay.instruction())
        overlay.stop()
        self.assertIsNone(overlay.wheel.wake)

    def test_navigation_reads_compensation_setting_on_each_start(self):
        from wheel_navigator_service import NavigatorPage

        store = Mock()
        page = NavigatorPage(store)
        catalogue = Mock(revision="rev", columns=60, entries={"a": livery(10), "b": livery(13)})
        page.pages["test"] = (Mock(), catalogue)
        with (patch("wheel_navigator_service.account_for") as account,
              patch("wheel_navigator_service.overlay_command") as command):
            account.return_value.read_layout_snapshot.return_value = (None, "rev")
            for enabled in (True, False):
                store.load.return_value.settings.dynamic_compensation = enabled
                page.request(dict(action="start", page="test", revision="rev", start="a", target="b"))
                self.assertIs(command.call_args.kwargs["dynamic_compensation"], enabled)

    def test_disabled_compensation_never_starts_collector(self):
        from wheel_navigator_win import WheelEvent

        factory = self.enterContext(patch("wheel_dynamic.FrameCapture"))
        self.enterContext(patch("wheel_navigator_overlay.OverlayWake"))
        overlay = self.trial_overlay()
        overlay.wheel.in_game.return_value = True
        overlay.capture = None
        overlay.dynamic_compensation = False
        overlay.calibration = calibrated()
        overlay.origin, overlay.target, overlay.columns = livery(10), livery(13), 60
        overlay.restart(allow_end_route=False)
        overlay.run.focus_changed(False)
        overlay.wheel.pending_events.return_value = [
            WheelEvent(overlay.start_at + gap, True, -120) for gap in [0, .004]]
        overlay.drain_events()
        self.assertEqual(overlay.run.position, 14)
        self.assertFalse(overlay.run.dynamic)
        overlay.restart(allow_end_route=False)
        self.assertEqual(overlay.run.position, 10)
        overlay.from_first, overlay.target = True, livery(59)
        overlay.restart()
        overlay.confirm_end()
        self.assertEqual(overlay.run.position, 60)
        factory.assert_not_called()

    def test_navigation_without_collector_counts_raw_and_resets(self):
        from wheel_navigator_win import WheelEvent

        factory = self.enterContext(patch("wheel_dynamic.FrameCapture"))
        factory.return_value.error = "missing"
        self.enterContext(patch("wheel_navigator_overlay.OverlayWake"))
        overlay = self.trial_overlay()
        overlay.wheel.in_game.return_value = True
        overlay.invalid = ""
        overlay.session = "test"
        overlay.capture = None
        overlay.calibration = calibrated()
        overlay.origin, overlay.target, overlay.columns = livery(10), livery(13), 60
        overlay.restart(allow_end_route=False)
        overlay.wheel.pending_events.return_value = [
            WheelEvent(overlay.start_at + gap, True, -120) for gap in [0, .004]]
        overlay.drain_events()
        self.assertEqual(overlay.run.position, 14)
        overlay.restart(allow_end_route=False)
        self.assertEqual(overlay.run.position, 10)
        factory.return_value.close.assert_called_once()

    def test_formal_and_batch_routes_refresh_after_last_notch_without_trial_log(self):
        from wheel_navigator_win import WheelEvent

        factory = self.enterContext(patch("wheel_dynamic.FrameCapture"))
        wake = self.enterContext(patch("wheel_navigator_overlay.OverlayWake")).return_value
        save = self.enterContext(patch("wheel_navigator_overlay.write_report"))
        for completion in (None, {"scope": "b"*64, "key": "target"}):
            with self.subTest(batch=bool(completion)):
                overlay = self.trial_overlay()
                overlay.wheel.in_game.return_value = True
                overlay.completion, overlay.capture = completion, None
                overlay.calibration = calibrated()
                overlay.origin, overlay.target, overlay.columns = livery(10), livery(13), 60
                source = factory.return_value
                source.error = ""
                source.done.is_set.return_value = False
                overlay.restart(allow_end_route=False)
                t = overlay.start_at
                start_ns = round(t*10**9)
                frames = [start_ns, start_ns+10_000_000]
                source.frames.return_value = frames
                overlay.wheel.pending_events.return_value = [
                    WheelEvent(t-.05, True, -120), WheelEvent(t+.011, True, -120),
                    WheelEvent(t+.019, True, -120)]
                overlay.on_wheel_update(None)
                self.assertIs(source.wake, wake.ready)
                self.assertGreater(overlay.run.position, 13)
                overlay.wheel.pending_events.return_value = ()
                frames.append(start_ns+30_000_000)
                overlay.on_wheel_update(None)
                self.assertIn("预计已到", overlay.instruction())
                self.assertEqual(overlay.run.wheel.ticks, -2)
                self.assertIsNone(source.wake)
                overlay.stop()
                self.assertIsNone(overlay.wheel.wake)
        self.assertEqual(factory.return_value.close.call_count, 2)
        save.assert_not_called()

    def test_navigation_rechecks_order_and_releases_collector_on_target_change(self):
        factory = self.enterContext(patch("wheel_dynamic.FrameCapture"))
        self.enterContext(patch("wheel_navigator_overlay.OverlayWake"))
        overlay = self.trial_overlay()
        overlay.capture = None
        overlay.wheel.in_game.return_value = True
        overlay.calibration = calibrated()
        overlay.origin, overlay.target, overlay.columns = livery(1), livery(10), 60
        overlay.order, overlay.design = "same", ("target",)
        overlay.restart(allow_end_route=False)
        overlay.wheel.in_game.return_value = False
        with patch("wheel_navigator_overlay.read_game_layout", return_value=(60, {})), \
                patch("wheel_navigator_overlay.game_order_revision", return_value="same"), \
                patch("wheel_navigator_overlay.design_signature", side_effect=[("target",), ("changed",)]):
            for revision in ("other metadata", "target replaced"):
                overlay.account.read_layout_snapshot.return_value = (Path("."), revision)
                overlay.pending_layout = Future()
                overlay.pending_layout.set_result((revision, 1, 1.1))
                overlay.poll()
                if revision == "other metadata":
                    self.assertFalse(overlay.invalid)
                    factory.return_value.close.assert_not_called()
        self.assertTrue(overlay.invalid)
        self.assertIsNone(overlay.run)
        factory.return_value.close.assert_called_once()

    def test_overlay_distinguishes_arrival_calibration_failure_and_overshoot(self):
        from wheel_navigator_overlay import Overlay

        overlay = Overlay.__new__(Overlay)
        overlay.invalid = ""
        overlay.capture = None
        overlay.waiting_end = False
        overlay.target = livery(10)
        overlay.calibration = calibrated()
        overlay.run = Navigation(livery(10), 30, overlay.calibration)
        self.assertIn("预计已到", overlay.instruction())
        overlay.run.focus_changed(True)
        overlay.run.add(-120)
        self.assertIn("向上", overlay.instruction())
        overlay.calibration = Calibration()
        overlay.cal_error = "bad record"
        self.assertIn("重置校准", overlay.instruction())

    def test_trial_record_drains_queue_and_never_updates_calibration(self):
        from wheel_navigator_overlay import Overlay
        from wheel_navigator_service import entry_view
        from wheel_navigator_win import WheelEvent

        overlay = Overlay.__new__(Overlay)
        overlay.session, overlay.invalid, overlay.revision = "example", "", "rev"
        overlay.check_layout = Mock()
        overlay.start_at = 10
        overlay.wheel = Mock()
        overlay.wheel.pending_events.return_value = [
            WheelEvent(9, True, 120), WheelEvent(11, True, -120), WheelEvent(11.005, True, -120), WheelEvent(12, False, 0)]
        overlay.capture = WheelTrial(livery(10), 30, calibrated(), dict(TrialTests.options, effective_fps=100))
        with tempfile.TemporaryDirectory() as temporary, patch("wheel_navigator_overlay.update_calibration") as update:
            overlay.directory = Path(temporary)
            result = overlay.handle(dict(action="record", revision="rev", session="example", end=entry_view(livery(13))))
            self.assertEqual(result["trial_result"]["compensated_column"], 13)
            self.assertEqual(result["trial_result"]["effective_fps"], 100)
            report = json.loads((overlay.directory / "trials/example.json").read_bytes())
            self.assertEqual((report["error"], report["compensated_error"]), (-1, 0))
            self.assertEqual(len(report["events"]), 3)
            self.assertFalse(overlay.session)
            update.assert_not_called()

    def test_standalone_shortcuts_confirm_reset_and_end_current_route(self):
        from wheel_navigator_overlay import Overlay

        factory = self.enterContext(patch("wheel_dynamic.FrameCapture"))
        factory.return_value.error = "missing"
        self.enterContext(patch("wheel_navigator_overlay.OverlayWake"))
        overlay = Overlay.__new__(Overlay)
        overlay.session, overlay.completion = "standalone", None
        overlay.invalid = ""
        overlay.capture = None
        overlay.origin, overlay.target = livery(1), livery(290)
        overlay.columns, overlay.from_first = 300, True
        overlay.calibration = calibrated()
        overlay.visible = True
        overlay.root, overlay.window = Mock(), Mock()
        overlay.title, overlay.text, overlay.help, overlay.name, overlay.headline = (Mock() for _ in range(5))
        overlay.wheel = Mock(error=None)
        overlay.wheel.pending_events.return_value = ()
        overlay.wheel.in_game.return_value = True
        overlay.wheel.shortcuts.return_value = set()
        overlay.restart()
        factory.assert_not_called()
        status = {"action": "status", "session": "standalone"}
        self.assertTrue(overlay.handle(status)["waiting_end"])
        with patch("wheel_navigator_overlay.record_location_completion") as mark:
            overlay.wheel.shortcuts.return_value = {0x70}
            overlay.poll()
            self.assertFalse(overlay.handle(status)["waiting_end"])
            self.assertEqual(overlay.run.position, 300)
            factory.assert_called_once()

            overlay.wheel.shortcuts.return_value = {0x71}
            overlay.poll()
            self.assertFalse(overlay.handle(status)["waiting_end"])
            self.assertEqual(overlay.target.column, 290)
            self.assertEqual(overlay.run.position, 1)
            self.assertEqual(overlay.run.state, "active")
            overlay.text.set.assert_called_with("滚轮向下  约剩 145 格")

            overlay.wheel.shortcuts.return_value = {0x72}
            overlay.poll()
            self.assertEqual(overlay.handle(status), {"active": False})
            self.assertEqual(factory.return_value.close.call_count, 2)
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
        overlay.title, overlay.text, overlay.help, overlay.name, overlay.headline = (Mock() for _ in range(5))
        overlay.wheel = Mock(error=None)
        overlay.wheel.pending_events.return_value = ()
        overlay.wheel.in_game.return_value = True
        overlay.wheel.shortcuts.side_effect = [{0x72}, set(), {0x72}]
        self.assertEqual(overlay.instruction(), "滚轮向下  约剩 58 格")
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
