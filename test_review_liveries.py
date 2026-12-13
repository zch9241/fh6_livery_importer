import hashlib
import io
import json
import os
import struct
import tempfile
import time
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from dedupe_liveries import deduplicate_batch
from livery_cache_lock import cache_guard
from livery_metadata import (
    CAR_NAMES_URL, MAX_HEADER, author_diagnostics, checked_header, read_car_names, replace_bytes, with_author,
)
from livery_vinyls import compare_vinyls, read_livery_payload, read_vinyls, verify_livery_author
from review_liveries import ReviewBatch, ReviewConflict, decode_vinyl, group_batch_candidates
from test_dedupe_liveries import write_livery
from test_unpack_liveries import zip_bytes
from unpack_liveries import scan_batch


def make_header(name, author="绘师甲", *, identity=bytes(8), carid=42, date_words=(0,) * 8):
    def text(value):
        raw = value.encode("utf-16le")
        return struct.pack("<I", len(raw) // 2) + raw

    car = struct.pack("<I", carid) if carid is not None else b""
    return (
        struct.pack("<I", 7) + text(name) + text("说明") + struct.pack("<8H", *date_words)
        + struct.pack("<I", 3 if car else 2)
        + identity + text(author) + bytes(28) + b"\x01\x02" + bytes(11) + car + bytes(range(16)) + b"tail"
    )


def vinyl_record(shape_id, *, x=2, y=3, scale=1, bgra=b"\x00\x20\x40\xff"):
    return struct.pack("<BH6f4sB", 2, shape_id, 0, x, y, scale, scale, 0, bgra, 0)


def vinyl_group(children=(), *, group_bitmap=b"", x=0, y=0, scale=1, lead=b""):
    bitmap = group_bitmap or bytes((len(children) + 7) // 8)
    header = struct.pack("<4fBHHH", x, y, scale, 0, 0, len(children), len(bitmap), 0)
    return header + bitmap + lead + b"".join(children)


def make_livery(surfaces, *, state=0, identity=bytes(8), artwork_tag=b"gyvl"):
    artwork = artwork_tag + b"".join(surfaces + [vinyl_group()] * (11 - len(surfaces)))
    prefix = bytearray(0x33)
    prefix[:4] = b"vlrc"
    struct.pack_into("<III", prefix, 4, 2, state, 0)
    struct.pack_into("<I", prefix, 0x10, 42)
    prefix[0x1A:0x1E] = b"yrvl"
    prefix[0x22:0x2A] = identity
    struct.pack_into("<I", prefix, 0x2F, len(artwork))
    raw = bytes(prefix) + artwork + b"yrvl" + bytes(48)
    compressed = zlib.compress(raw)
    return struct.pack("<II", len(compressed), len(raw)) + compressed


class MetadataTests(unittest.TestCase):
    def test_v7_dynamic_fields_and_read_only_kinds(self):
        raw = bytearray(make_header("车🚗", "原名", date_words=(2026, 12, 99, 8, 9, 10, 11, 12)))
        header = checked_header(raw)
        self.assertEqual(header.description, "说明")
        self.assertEqual(header.card_fields()["game_time"], "2026-12-08 09:10:11.012")
        struct.pack_into("<I", raw, header.author_end + 37, 123)
        for kind in (4, 5):
            struct.pack_into("<I", raw, header.author_offset - 4, kind)
            parsed = checked_header(raw)
            self.assertEqual((parsed.kind, parsed.carid, parsed.declared_layers), (kind, 42, 123))
            self.assertEqual(parsed.asset_id, bytes(range(16)).hex().upper())
            with self.assertRaisesRegex(ValueError, "仅支持读取"):
                with_author(raw, parsed.identity())

    def test_missing_unreadable_and_unexpected_are_distinct(self):
        missing = author_diagnostics(" ", None, "0" * 16)
        self.assertEqual(missing, {"name_missing": True, "header": "unreadable", "body": "missing", "same": None})
        self.assertEqual(author_diagnostics("A", "F" * 16, "F" * 16)["header"], "unexpected")
        two = author_diagnostics("A", "0100000000000900", "0200000000000900")
        self.assertEqual((two["header"], two["body"], two["same"]), ("matched", "matched", False))

    def test_section_counts_contributors_and_paint_are_bounded(self):
        logo = vinyl_record(0x8001)[:-1] + b"\x01"
        group = vinyl_group([vinyl_group([logo])], group_bitmap=b"\x01")
        data = bytearray(read_livery_payload(make_livery([group]), 42).data)
        struct.pack_into("<I", data, 30, 19)
        struct.pack_into("<I", data, len(data) - 48, 1)
        struct.pack_into("<I", data, len(data) - 4, 1)
        data.extend(b"yrvl" + bytes(8) + struct.pack("<BBH6x", 0, 2, 1))
        data.extend(bytes(14) + b"\x01" + bytes(12) + struct.pack("<I", 1) + bytes(8) + b"yrvl" + bytes(4))

        def parse(payload):
            compressed = zlib.compress(payload)
            return read_livery_payload(struct.pack("<II", len(compressed), len(payload)) + compressed, 42)

        body = parse(data)
        meta = body.metadata()
        self.assertEqual(meta["sections"], [1] + [0] * 10)
        self.assertEqual((meta["contributors"], meta["paint_records"], meta["panels"]), (1, 1, 1))
        self.assertTrue(meta["custom_paint"])
        self.assertEqual(body.read_vinyls().statistics(), {"tree_layers": 1, "groups": 1, "masks": 1, "logos": 1})
        self.assertNotIn("custom_paint", parse(data[:-9]).metadata())
        struct.pack_into("<I", data, 47, 0xffffffff)
        self.assertNotIn("sections", parse(data).metadata())


class CarNameTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("livery_metadata._cached_car_names_url", None))
        self.enterContext(patch("livery_metadata._cached_car_names", {}))
        self.enterContext(patch("livery_metadata._next_car_names_refresh", 0))
        self.open_url = self.enterContext(patch("livery_metadata.urlopen"))

    def test_cdn_and_legacy_setting_share_the_fh6_table(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"LOCALAPPDATA": temporary}):
            legacy = Path(temporary) / "FH6LiveryViewer" / "cars_online.json"
            legacy.parent.mkdir()
            legacy.write_text('{"42":"Legacy"}', encoding="utf-8")
            self.open_url.return_value = io.BytesIO(b'{"fh5":{"42":"FH5"},"fh6":{"42":"FH6"}}')
            self.assertEqual(read_car_names(legacy), {42: "FH6"})
            self.assertEqual(read_car_names(), {42: "FH6"})
            self.open_url.assert_called_once_with(CAR_NAMES_URL, timeout=3)

    def test_offline_then_recovery_and_invalid_refresh(self):
        self.open_url.side_effect = [TimeoutError(), io.BytesIO(b'{"42":"Car"}'), io.BytesIO(b"not JSON")]
        clock = self.enterContext(patch("livery_metadata.monotonic", return_value=100))
        self.assertEqual(read_car_names(), {})
        self.assertEqual(read_car_names(), {})
        clock.return_value += 61
        self.assertEqual(read_car_names(), {42: "Car"})
        clock.return_value += 3601
        self.assertEqual(read_car_names(), {42: "Car"})
        self.assertEqual(self.open_url.call_count, 3)

    def test_source_change_never_reuses_previous_cdn_data_or_retry_delay(self):
        custom = "https://mirror.example/fh6/cars.json"
        self.open_url.side_effect = [io.BytesIO(b'{"42":"Default"}'), TimeoutError(), io.BytesIO(b'{"42":"Other"}')]
        self.assertEqual(read_car_names(), {42: "Default"})
        self.assertEqual(read_car_names(cdn_url=custom), {})
        self.assertEqual(read_car_names(cdn_url=custom + "?v=2"), {42: "Other"})
        self.assertEqual([c.args[0] for c in self.open_url.call_args_list], [CAR_NAMES_URL, custom, custom + "?v=2"])
        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary) / "cars.json"
            local.write_bytes(b'{"42":"Local"}')
            self.assertEqual(read_car_names(local, custom), {42: "Local"})
        self.assertEqual(self.open_url.call_count, 3)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("livery_metadata.online_car_names", return_value={}))
        self.enterContext(patch("import_liveries.game_running", return_value=False))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve(strict=True)
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()
        self.save = self.root / "ContainersRoot"
        self.save.mkdir()
        self.first_target = "Livery_0042_20261122142554"
        self.second_target = "Livery_0042_20261122142555"
        self.first = {"header": make_header("星空 v1"), "C_livery": b"v1", "bigThumb.webp": b"first"}
        self.second = {"header": make_header("星空 v2"), "C_livery": b"v2", "bigThumb.webp": b"second"}

    def add_download(self, package, target, files):
        path = self.downloads / package
        path.write_bytes(zip_bytes({f"{target}/{name}": data for name, data in files.items()}))
        return path

    def review_batch(self):
        manifest = scan_batch(self.downloads, self.root / "staging")
        deduplicate_batch(manifest, self.save, save_copy=True)
        return ReviewBatch(manifest)

    def test_batch_thumbnail_waits_for_cache_lock(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local")}):
            self.add_download("01-v1.zip", self.first_target, self.first)
            review = self.review_batch()
            candidate_id, = review.candidates
            waiting = Event()

            def observe_wait(delay):
                waiting.set()
                time.sleep(delay)

            with ThreadPoolExecutor(max_workers=1) as worker, patch("livery_cache_lock.sleep", observe_wait):
                with cache_guard(review.batch):
                    request = worker.submit(review.thumbnail, "batch", candidate_id)
                    self.assertTrue(waiting.wait(timeout=3))
                    self.assertFalse(request.done())
                self.assertEqual(request.result(timeout=3), self.first["bigThumb.webp"])

    def test_same_car_without_save_and_remove_one_version(self):
        first_download = self.add_download("01-v1.zip", self.first_target, self.first)
        second_download = self.add_download("02-v2.zip", self.second_target, self.second)
        original_archives = [first_download.read_bytes(), second_download.read_bytes()]
        review = self.review_batch()
        report = review.update()
        first, second = report["candidates"]
        self.assertEqual(report["pending_import"], [])
        self.assertEqual(report["phase"], "batch")
        self.assertEqual([first["status"], second["status"]], ["retained", "retained"])
        self.assertEqual(first["card"]["name"], "星空 v1")
        self.assertEqual(first["card"]["author"], "绘师甲")
        comparison, = first["comparisons"]
        self.assertEqual(comparison["candidate_id"], second["id"])
        self.assertEqual(comparison["different_files"], ["bigThumb.webp", "C_livery", "header"])
        self.assertEqual(comparison["same_files"], [])

        report = review.update({"candidate_id": first["id"], "action": "remove"})
        self.assertEqual(report["pending_import"], [])
        report = review.update({"action": "complete_batch"})
        self.assertEqual([item["id"] for item in report["pending_import"]], [second["id"]])
        self.assertFalse((review.batch / first["staged_path"]).parent.exists())
        self.assertTrue((review.batch / second["staged_path"]).is_dir())
        removed = report["candidates"][0]
        self.assertEqual(removed["status"], "removed")
        self.assertEqual(removed["card"]["name"], "星空 v1")
        self.assertEqual(removed["card"]["author"], "绘师甲")
        self.assertEqual(removed["card"]["target_name"], self.first_target)
        self.assertIsNone(removed["card"]["thumbnail"])
        self.assertEqual(removed["sources"][0]["source_archive"], first_download.name)
        self.assertEqual([first_download.read_bytes(), second_download.read_bytes()], original_archives)
        self.assertEqual(list(self.save.iterdir()), [])
        self.assertEqual(ReviewBatch(review.manifest_path).update(), report)

    def test_review_scores_vinyls_independently_of_thumbnail_and_metadata(self):
        shared, old, new = map(vinyl_record, (101, 102, 103))
        first_body = make_livery([vinyl_group([shared, old])])
        same_vinyls = make_livery([vinyl_group([shared, old])], state=1)
        changed_vinyls = make_livery([vinyl_group([shared, new])])
        self.add_download("01-v1.zip", self.first_target, {**self.first, "C_livery": first_body})
        self.add_download("02-same.zip", self.second_target, {**self.second, "C_livery": same_vinyls})
        self.add_download("03-v2.zip", "Livery_0042_20261122142556", {**self.first, "C_livery": changed_vinyls})
        self.add_download("04-invalid.zip", "Livery_0042_20261122142557", self.second)
        saved_body = make_livery([vinyl_group([shared, old])], state=2)
        write_livery(self.save / "Livery_0042_20261122142558", {**self.second, "C_livery": saved_body})

        review = self.review_batch()
        first, *_ = review.update()["candidates"]
        by_id = {other["candidate_id"]: other for other in first["comparisons"] if other["kind"] == "batch"}
        self.assertEqual(by_id["000002"]["vinyl_similarity"], {
            "score": 100, "matching": 2, "candidate_layers": 2, "comparison_layers": 2,
        })
        self.assertIn("bigThumb.webp", by_id["000002"]["different_files"])
        self.assertEqual(by_id["000003"]["different_files"], ["C_livery"])
        self.assertEqual(by_id["000003"]["same_files"], ["bigThumb.webp", "header"])
        self.assertEqual(by_id["000003"]["vinyl_similarity"]["score"], 50)
        self.assertIsNone(by_id["000004"]["vinyl_similarity"])
        self.assertTrue(by_id["000004"]["card"]["vinyl_error"])
        self.assertEqual(len(by_id), len(first["comparisons"]))
        first, *_ = review.update({"action": "complete_batch"})["candidates"]
        saved, = first["comparisons"]
        self.assertEqual(saved["kind"], "save")
        self.assertEqual(saved["vinyl_similarity"]["score"], 100)

    def test_author_fields_keep_each_source_when_the_name_is_blank_or_unreadable(self):
        header_identity = bytes.fromhex("1020304050607080")
        body_identity = bytes.fromhex("AABBCCDDEEFF1122")
        self.add_download("01-blank.zip", self.first_target, {
            **self.first,
            "header": make_header("星空 v1", "   ", identity=header_identity),
            "C_livery": make_livery([], identity=body_identity),
        })
        self.add_download("02-invalid-name.zip", self.second_target, {
            **self.second,
            "header": make_header("星空 v2", "\0", identity=header_identity),
            "C_livery": make_livery([], identity=body_identity, artwork_tag=b"xxxx"),
        })
        write_livery(self.save / "Livery_0042_20261122142556", {
            **self.second, "header": b"bad header", "C_livery": make_livery([], identity=body_identity),
        })

        review = self.review_batch()
        first, second = review.update()["candidates"]
        self.assertEqual(first["card"]["author"], "   ")
        self.assertIsNone(second["card"]["author"])
        self.assertTrue(second["card"]["metadata_error"])
        self.assertTrue(second["card"]["vinyl_error"])
        for item in (first, second):
            self.assertEqual(item["card"]["header_author_identity"], "1020304050607080")
            self.assertEqual(item["card"]["body_author_identity"], "AABBCCDDEEFF1122")
        first, _ = review.update({"action": "complete_batch"})["candidates"]
        saved, = [other["card"] for other in first["comparisons"]]
        self.assertIsNone(saved["header_author_identity"])
        self.assertEqual(saved["body_author_identity"], "AABBCCDDEEFF1122")

    def test_metadata_preview_and_confirmed_author_edit_only_touch_one_staged_pair(self):
        blank = {**self.first, "header": make_header("空作者", "", carid=43),
                 "C_livery": make_livery([], identity=b"BODY TAG")}
        unknown = {**self.second, "header": make_header("未收录", "陌生作者", identity=b"UNKNOWN!")}
        malformed = {**self.second, "header": b"invalid"}
        target_three = "Livery_0042_20261122142556"
        downloads = [
            self.add_download("01-blank.zip", self.first_target, blank),
            self.add_download("02-unknown.zip", self.second_target, unknown),
            self.add_download("03-malformed.zip", target_three, malformed),
        ]
        original_archives = [archive.read_bytes() for archive in downloads]
        saved_headers = []
        for index, (name, identity) in enumerate([("画师长名🚗", b"identity")] * 2 + [
            ("画师长名🚗", b"distinct"), ("A", b"shorttag"), ("", b"emptytag"),
        ]):
            folder = self.save / f"Livery_0044_202611221425{50 + index:02}"
            folder.mkdir()
            path = folder / "header"
            path.write_bytes(make_header("来源", name, identity=identity, carid=44))
            saved_headers.append((path, path.read_bytes()))

        bad_header = self.save / "Livery_0044_20261122142555" / "header"
        bad_header.parent.mkdir()
        bad_header.write_bytes(b"bad")
        oversized = self.save / "Livery_0044_20261122142556" / "header"
        oversized.parent.mkdir()
        with oversized.open("wb") as stream:
            stream.truncate(MAX_HEADER + 1)
        (self.save / "Livery_0044_20261122142557").mkdir()
        for directory, header in (
            ("CustomRoute_0000_20260925160635", b"route header"),
            ("Estate_35a84aa3-c7a7-4f4b-bc51-190c717650b4", b"estate header"),
            ("BaseLivery_0044_m0_20261122142550", make_header("底版", "应忽略的作者")),
        ):
            folder = self.save / directory
            folder.mkdir()
            (folder / "header").write_bytes(header)

        car_table = self.root / "cars.json"
        car_table.write_text('{"fh6":{"42":"Example 42"}}', encoding="utf-8")
        review = ReviewBatch(self.review_batch().manifest_path, cars_json=car_table)
        with self.assertRaises(ReviewConflict):
            review.update({"action": "open_metadata"})
        review.update({"action": "complete_batch"})
        report = review.update({"action": "open_metadata"})
        first, second, third = report["candidates"]
        self.assertEqual(report["phase"], "metadata")
        self.assertEqual(report["metadata"]["items"][0], {
            "id": first["id"], "directory_carid": "0042", "header_carid": 43,
            "car_name": "Example 42", "author_in_save": False, "author_identity_differs": False,
        })
        self.assertEqual(first["card"]["body_author_identity"], b"BODY TAG".hex().upper())
        self.assertFalse(report["metadata"]["items"][1]["author_in_save"])
        self.assertTrue(third["card"]["metadata_error"])
        self.assertEqual(len(report["pending_import"]), 3)
        self.assertEqual(report["metadata"]["authors"], [
            {"name": "A", "identity": b"shorttag".hex().upper(), "source_count": 1},
            {"name": "画师长名🚗", "identity": b"distinct".hex().upper(), "source_count": 1},
            {"name": "画师长名🚗", "identity": b"identity".hex().upper(), "source_count": 2},
        ])
        self.assertEqual(report["metadata"]["unreadable_sources"], 2)
        self.assertCountEqual(report["metadata"]["scan_failures"], [
            {"path": str(bad_header), "reason": "无法解析 header：仅支持 FH6 版本 7 的 header"},
            {"path": str(oversized), "reason": "无法读取 header：header 文件过大"},
        ])
        choice = {
            "action": "edit_author", "candidate_id": first["id"], "header_sha256": first["sha256"]["header"],
            "body_sha256": first["sha256"]["C_livery"],
            "confirmed": True, "author_name": "画师长名🚗", "author_identity": b"identity".hex().upper(),
        }
        with self.assertRaises(ValueError):
            review.update({**choice, "confirmed": False})
        with self.assertRaises(ReviewConflict):
            review.update({**choice, "author_identity": b"notfound".hex().upper()})
        with self.assertRaises(ReviewConflict):
            review.update({**choice, "candidate_id": third["id"], "header_sha256": third["sha256"]["header"],
                           "body_sha256": third["sha256"]["C_livery"]})
        with self.assertRaisesRegex(ReviewConflict, "无法读取 C_livery"):
            review.update({**choice, "candidate_id": second["id"], "header_sha256": second["sha256"]["header"],
                           "body_sha256": second["sha256"]["C_livery"]})
        with self.assertRaises(ReviewConflict):
            review.update({**choice, "body_sha256": second["sha256"]["C_livery"]})
        self.assertFalse((review.batch / "author-edits").exists())

        path = review.batch / first["staged_path"] / "header"
        body = path.with_name("C_livery")
        report = review.update(choice)
        edited, *_ = report["pending_import"]
        updated = path.read_bytes()
        self.assertEqual(updated, make_header("空作者", "画师长名🚗", identity=b"identity", carid=43))
        self.assertEqual(edited["author_edit"]["asset_id"], bytes(range(16)).hex().upper())
        self.assertEqual(edited["author_edit"]["before"], {
            "name": "", "identity": "0" * 16, "body_identity": b"BODY TAG".hex().upper(),
        })
        self.assertEqual((review.batch / edited["author_edit"]["backup"]).read_bytes(), blank["header"])
        self.assertEqual((review.batch / edited["author_edit"]["body_backup"]).read_bytes(), blank["C_livery"])
        self.assertEqual(edited["sha256"]["header"], hashlib.sha256(updated).hexdigest())
        self.assertEqual(edited["sha256"]["C_livery"], hashlib.sha256(body.read_bytes()).hexdigest())
        verify_livery_author(blank["C_livery"], body.read_bytes(), 42, choice["author_identity"])
        self.assertEqual(ReviewBatch(review.manifest_path, cars_json=car_table).update(), report)
        with self.assertRaises(ReviewConflict):
            review.update(choice)  # The prior before/after preview is stale.

        short = review.update({
            **choice, "header_sha256": edited["sha256"]["header"], "author_name": "A",
            "body_sha256": edited["sha256"]["C_livery"],
            "author_identity": b"shorttag".hex().upper(),
        })
        self.assertEqual(path.read_bytes(), make_header("空作者", "A", identity=b"shorttag", carid=43))
        verify_livery_author(blank["C_livery"], body.read_bytes(), 42, b"shorttag".hex().upper())
        for item, original in [(first, blank), (second, unknown), (third, malformed)]:
            for filename, raw in original.items():
                if item is not first or filename == "bigThumb.webp":
                    self.assertEqual((review.batch / item["staged_path"] / filename).read_bytes(), raw)
        self.assertEqual([archive.read_bytes() for archive in downloads], original_archives)
        for source, raw in saved_headers:
            self.assertEqual(source.read_bytes(), raw)

        restored = review.update({
            **choice, "action": "restore_author", "header_sha256": short["pending_import"][0]["sha256"]["header"],
            "body_sha256": short["pending_import"][0]["sha256"]["C_livery"],
        })
        self.assertEqual(path.read_bytes(), blank["header"])
        self.assertEqual(body.read_bytes(), blank["C_livery"])
        self.assertNotIn("author_edit", restored["pending_import"][0])
        self.assertEqual(review.update({"action": "reopen_save"})["phase"], "save")

    def test_author_edit_recovers_if_interrupted_and_rejects_unrecorded_body(self):
        original_body = make_livery([vinyl_group([vinyl_record(101)])])
        self.add_download("01.zip", self.first_target, {**self.first, "C_livery": original_body})
        source = self.save / "Livery_0044_20261122142550"
        source.mkdir()
        identity = b"verified"
        (source / "header").write_bytes(make_header("来源", "另一位", identity=identity, carid=44))

        review = self.review_batch()
        review.update({"action": "complete_batch"})
        report = review.update({"action": "open_metadata"})
        item, = report["pending_import"]
        path = review.batch / item["staged_path"] / "header"
        body = path.with_name("C_livery")
        choice = {
            "action": "edit_author", "candidate_id": item["id"], "header_sha256": item["sha256"]["header"],
            "body_sha256": item["sha256"]["C_livery"],
            "confirmed": True, "author_name": "另一位", "author_identity": identity.hex().upper(),
        }

        def interrupt_body(path_to_write, data, **kwargs):
            if path_to_write == body:
                raise OSError("interrupted replacement")
            replace_bytes(path_to_write, data, **kwargs)

        with patch("livery_metadata.replace_bytes", side_effect=interrupt_body):
            with self.assertRaises(OSError):
                review.update(choice)
        self.assertEqual(checked_header(path.read_bytes()).author, "另一位")
        self.assertEqual(body.read_bytes(), original_body)
        review = ReviewBatch(review.manifest_path)
        with patch("review_liveries.write_report", side_effect=OSError("interrupted report")):
            with self.assertRaises(OSError):
                review.update()
        review = ReviewBatch(review.manifest_path)
        edited, = review.update()["pending_import"]
        updated = body.read_bytes()
        verify_livery_author(original_body, updated, 42, choice["author_identity"])
        self.assertEqual(read_livery_payload(original_body, 42).read_vinyls(),
                         read_livery_payload(updated, 42).read_vinyls())
        self.assertIn("author_edit", edited)

        body.write_bytes(original_body)
        report = review.update()
        self.assertEqual(report["pending_import"], [])
        self.assertEqual(report["candidates"][0]["status"], "invalid_stage")
        self.assertIn("作者修改记录校验失败", report["candidates"][0]["reason"])

        body.write_bytes(updated)
        review.update({"action": "reopen_save"})
        unlink = Path.unlink

        def interrupt_removal(file, *args, **kwargs):
            if file == path:
                raise OSError("interrupted removal")
            unlink(file, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt_removal), self.assertRaises(OSError):
            review.update({"action": "remove", "candidate_id": item["id"]})
        self.assertFalse(body.exists())
        self.assertTrue(path.exists())
        removed = ReviewBatch(review.manifest_path).update()["candidates"][0]
        self.assertFalse(path.exists())
        self.assertEqual(removed["card"]["author"], "另一位")
        self.assertEqual(removed["card"]["body_author_identity"], choice["author_identity"])
        self.assertEqual((review.batch / edited["author_edit"]["backup"]).read_bytes(), self.first["header"])

    def test_staged_single_field_edits_preserve_conflict_and_compose(self):
        files = {**self.first, "C_livery": make_livery([], identity=b"original")}
        self.add_download("01.zip", self.first_target, files)
        review = self.review_batch()
        review.update({"action": "complete_batch"})
        item, = review.update({"action": "open_metadata"})["pending_import"]
        stage = review.batch / item["staged_path"]

        def edit(current, **selection):
            return review.update({"action": "edit_author", "candidate_id": current["id"], "confirmed": True,
                                  "header_sha256": current["sha256"]["header"],
                                  "body_sha256": current["sha256"]["C_livery"], **selection})["pending_import"][0]

        for invalid in ("  ", "a\0b", None):
            with self.assertRaises(ReviewConflict):
                edit(item, scope="name", author_name=invalid)
        cleared = edit(item, scope="name", author_name="")
        self.assertEqual(checked_header((stage / "header").read_bytes()).author, "")
        self.assertEqual((stage / "C_livery").read_bytes(), files["C_livery"])
        renamed = edit(cleared, scope="name", author_name="新名字🚗")
        self.assertEqual((stage / "C_livery").read_bytes(), files["C_livery"])
        self.assertEqual(renamed["author_edit"]["after"]["body_identity"], b"original".hex().upper())
        synced = edit(renamed, scope="identity", manual_identity="0100000000000900")
        self.assertEqual(synced["author_edit"]["after"]["name"], "新名字🚗")
        renamed_again = edit(synced, scope="name", author_name="二次修改")
        self.assertEqual(renamed_again["sha256"]["C_livery"], synced["sha256"]["C_livery"])
        for invalid in ({}, {"author_name": None}, {"author_name": "  "}, {"author_name": "A", "author_identity": "1"*16}):
            with self.assertRaises(ReviewConflict):
                edit(renamed_again, scope="both", manual_identity="a"*16, **invalid)
        combined = edit(renamed_again, scope="both", author_name="", manual_identity="a"*16)
        self.assertEqual(combined["author_edit"]["after"], {"name": "", "identity": "A"*16, "body_identity": "A"*16})
        edit(combined, action="restore_author")
        for name, expected in files.items():
            self.assertEqual((stage / name).read_bytes(), expected)

    def test_manual_identity_preserves_name_and_restores_without_saved_authors(self):
        files = {**self.first, "C_livery": make_livery([], identity=b"original")}
        self.add_download("01.zip", self.first_target, files)
        review = self.review_batch()
        review.update({"action": "complete_batch"})
        report = review.update({"action": "open_metadata"})
        self.assertEqual(report["metadata"]["authors"], [])
        item, = report["pending_import"]
        choice = {
            "action": "edit_author", "candidate_id": item["id"], "confirmed": True,
            "header_sha256": item["sha256"]["header"], "body_sha256": item["sha256"]["C_livery"],
        }
        for invalid in ("", "F" * 15, "F" * 17, "G" * 16, " 1" * 8, None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "16 位十六进制"):
                review.update({**choice, "manual_identity": invalid})
        identity = "f5948dc8fa010900"
        edited, = review.update({**choice, "manual_identity": identity})["pending_import"]
        stage = review.batch / item["staged_path"]
        self.assertEqual(checked_header((stage / "header").read_bytes()).identity(),
                         {"name": "绘师甲", "identity": identity.upper()})
        verify_livery_author(files["C_livery"], (stage / "C_livery").read_bytes(), 42, identity.upper())
        review.update({**choice, "action": "restore_author", "header_sha256": edited["sha256"]["header"],
                       "body_sha256": edited["sha256"]["C_livery"]})
        for name, original in files.items():
            self.assertEqual((stage / name).read_bytes(), original)

    def test_author_edit_can_sync_the_body_even_when_header_is_already_correct(self):
        identity = b"verified"
        header = make_header("星空", "作者", identity=identity)
        original_body = make_livery([])
        self.add_download("01.zip", self.first_target, {**self.first, "header": header, "C_livery": original_body})
        write_livery(self.save / self.second_target, {
            **self.second, "header": make_header("存档", "作者", identity=identity),
            "C_livery": make_livery([], identity=identity),
        })
        review = self.review_batch()
        item, = review.update({"action": "complete_batch"})["candidates"]
        review.update({"action": "approve", "candidate_id": item["id"]})
        report = review.update({"action": "open_metadata"})
        after = {"name": "作者", "identity": identity.hex().upper()}
        pending, = report["pending_import"]
        stage = review.batch / item["staged_path"]
        self.assertNotIn("author_edit", pending)
        synced, = review.update({
            "action": "edit_author", "candidate_id": item["id"], "confirmed": True,
            "header_sha256": pending["sha256"]["header"], "body_sha256": pending["sha256"]["C_livery"],
            "author_name": after["name"], "author_identity": after["identity"],
        })["pending_import"]
        self.assertEqual((stage / "header").read_bytes(), header)
        self.assertEqual(synced["author_edit"]["after"]["body_identity"], after["identity"])
        self.assertEqual((review.batch / synced["author_edit"]["body_backup"]).read_bytes(), original_body)

    def test_author_name_matches_independently_of_identity_in_all_reviews(self):
        original = {**self.first, "header": make_header("A", "Alice", identity=b"first-id"),
                    "C_livery": make_livery([], identity=b"first-id")}
        other = {**self.second, "header": make_header("B", "aLiCe", identity=b"other-id"),
                 "C_livery": make_livery([], identity=b"other-id")}
        self.add_download("01.zip", self.first_target, original)
        self.add_download("02.zip", self.second_target, other)
        write_livery(self.save / "Livery_0042_20261122142599", {**other, "bigThumb.webp": b"saved"})
        review = self.review_batch()
        first = review.update()["candidates"][0]
        comparison, = first["comparisons"]
        self.assertTrue(comparison["same_author"])
        self.assertTrue(comparison["author_identity_differs"])
        first = review.update({"action": "complete_batch"})["candidates"][0]
        comparison, = first["comparisons"]
        self.assertTrue(comparison["same_author"])
        self.assertTrue(comparison["author_identity_differs"])
        review.update({"action": "approve", "candidate_id": first["id"]})
        preview, = review.update({"action": "open_metadata"})["metadata"]["items"]
        self.assertTrue(preview["author_in_save"])
        self.assertTrue(preview["author_identity_differs"])

    def test_observed_car_header_trailers_maintain_carid_and_asset_bytes(self):
        original = make_header("涂装", "旧作者", carid=712)
        marker = checked_header(original).author_end + 28
        for tag in (b"\x01\x02", b"\x01\x00", b"\x00\x02"):
            with self.subTest(tag=tag):
                raw = original[:marker] + tag + original[marker + 2:]
                edited = with_author(raw, {"name": "New", "identity": "ABCDEF0102030405"})
                before, after = checked_header(raw), checked_header(edited)
                self.assertEqual(before.carid, 712)
                self.assertEqual(after.carid, 712)
                self.assertEqual(before.asset_id, after.asset_id)
                self.assertEqual(raw[before.author_end:], edited[after.author_end:])

    def test_vinyl_group_placement_and_surface_affect_matches(self):
        grouped = make_livery([vinyl_group([
            vinyl_group([vinyl_record(101)], x=10, y=20, scale=2, lead=b"\x00"),
        ], group_bitmap=b"\x01")])
        flattened = make_livery([vinyl_group([vinyl_record(101, x=14, y=26, scale=2)])])
        moved = make_livery([vinyl_group(), vinyl_group([vinyl_record(101, x=14, y=26, scale=2)])])
        grouped_vinyls = read_vinyls(grouped, 42)
        self.assertEqual(compare_vinyls(grouped_vinyls, read_vinyls(flattened, 42))["score"], 100)
        self.assertEqual(compare_vinyls(grouped_vinyls, read_vinyls(moved, 42))["score"], 0)
        self.assertIsNone(compare_vinyls(read_vinyls(make_livery([]), 42), read_vinyls(make_livery([]), 42)))
        with self.assertRaisesRegex(ValueError, "车型 ID"):
            read_vinyls(grouped, 55)
        with self.assertRaisesRegex(ValueError, "压缩长度"):
            read_vinyls(grouped[:-1], 42)

    def test_batch_gate_and_existing_save_blocks(self):
        self.add_download("01-v1.zip", self.first_target, self.first)
        self.add_download("02-v2.zip", self.first_target, self.second)
        self.add_download("03-independent.zip", "Livery_0055_20261122142555", self.second)
        review = self.review_batch()
        report = review.update()
        first, second, independent = report["candidates"]
        self.assertEqual(first["batch_conflicts"], [second["id"]])
        self.assertTrue(first["comparisons"][0]["directory_conflict"])
        approve_first = {"candidate_id": first["id"], "action": "approve"}
        approve_second = {"candidate_id": second["id"], "action": "approve"}
        with self.assertRaisesRegex(ReviewConflict, "同名目录"):
            review.update({"action": "complete_batch"})
        with self.assertRaisesRegex(ReviewConflict, "完成同批审核"):
            review.update(approve_first)
        review.update({"candidate_id": second["id"], "action": "skip"})
        report = review.update({"action": "complete_batch"})
        self.assertEqual([item["id"] for item in report["pending_import"]], [first["id"], independent["id"]])
        self.assertEqual(report["phase"], "save")
        with self.assertRaisesRegex(ReviewConflict, "返回同批审核"):
            review.update({"candidate_id": second["id"], "action": "reset"})

        write_livery(self.save / self.first_target, {**self.first, "header": make_header("存档涂装")})
        report = review.update()
        first, second, independent = report["candidates"]
        self.assertEqual(first["status"], "blocked_save")
        self.assertEqual(first["save_conflict"], self.first_target)
        self.assertEqual(first["comparisons"][0]["different_files"], ["header"])
        self.assertEqual([item["id"] for item in report["pending_import"]], [independent["id"]])
        with self.assertRaises(ReviewConflict):
            review.update(approve_first)
        review.update({"action": "reopen_batch"})
        report = review.update({"candidate_id": second["id"], "action": "reset"})
        self.assertTrue(report["batch_conflicts"])
        self.assertEqual(report["pending_import"], [])
        self.assertFalse(report["candidates"][0]["save_conflict"])
        with self.assertRaises(ReviewConflict):
            review.update(approve_second)

    def test_batch_grouping_uses_all_pair_scores_and_reserves_same_names(self):
        items = []
        scores = {("a", "b"): 95, ("a", "c"): 60, ("b", "c"): 90, ("d", "e"): 0}
        for key in "abcde":
            comparisons = [
                {"candidate_id": peer, "vinyl_similarity": {"score": scores.get(tuple(sorted((key, peer))), 0)}}
                for peer in "abcde" if peer != key
            ]
            items.append({
                "id": key, "carid": "0042", "target_name": "same" if key in "de" else key,
                "comparisons": comparisons,
            })
        self.assertEqual(group_batch_candidates(items), [{
            "carid": "0042", "conflicts": [["d", "e"]], "similar": [["a", "b"]], "other": ["c"],
        }])

    def test_mark_old_version_only_records_cleanup_hint(self):
        saved = self.save / self.first_target
        write_livery(saved, self.first)
        self.add_download("v2.zip", self.second_target, self.second)
        review = self.review_batch()
        item, = review.update({"action": "complete_batch"})["candidates"]
        report = review.update({
            "candidate_id": item["id"], "action": "approve", "old_directory": self.first_target,
            "old_sha256": item["comparisons"][0]["card"]["sha256"],
        })
        self.assertEqual(report["decisions"][item["id"]]["old_sha256"], item["comparisons"][0]["card"]["sha256"])
        self.assertEqual(report["old_versions"], [{"candidate_id": item["id"], "save_directory": self.first_target}])
        self.assertEqual({path.name: path.read_bytes() for path in saved.iterdir()}, self.first)
        self.assertEqual(ReviewBatch(review.manifest_path).update()["old_versions"], report["old_versions"])
        self.assertEqual(review.update({"candidate_id": item["id"], "action": "skip"})["old_versions"], [])

    def test_legacy_deferred_decision_stays_excluded_and_new_deferral_is_rejected(self):
        self.add_download("v1.zip", self.first_target, self.first)
        review = self.review_batch()
        item, = review.update()["candidates"]
        candidate_id = item["id"]
        report = review.update({"candidate_id": candidate_id, "action": "skip"})
        report["decisions"][candidate_id]["action"] = "defer"
        review.report_path.write_text(json.dumps(report), encoding="utf-8")

        reopened = ReviewBatch(review.manifest_path)
        report = reopened.update()
        self.assertEqual(report["pending_import"], [])
        self.assertEqual(report["candidates"][0]["status"], "skipped")
        self.assertEqual(report["decisions"][candidate_id]["action"], "defer")
        self.assertTrue((reopened.batch / item["staged_path"]).is_dir())
        with self.assertRaisesRegex(ValueError, "无效的审核操作"):
            reopened.update({"candidate_id": candidate_id, "action": "defer"})
        report = reopened.update({"candidate_id": candidate_id, "action": "reset"})
        self.assertEqual(report["pending_import"], [])
        report = reopened.update({"action": "complete_batch"})
        self.assertEqual([entry["id"] for entry in report["pending_import"]], [candidate_id])

    def test_interrupted_removal_preserves_audit_and_resumes(self):
        download = self.add_download("v1.zip", self.first_target, self.first)
        original_digest = hashlib.sha256(download.read_bytes()).digest()
        review = self.review_batch()
        item, = review.update()["candidates"]
        directory = review.batch / item["staged_path"]
        unlink = Path.unlink

        def interrupted(path, *args, **kwargs):
            if path == directory / "header":
                raise PermissionError("simulated interruption")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupted), self.assertRaises(PermissionError):
            review.update({"candidate_id": item["id"], "action": "remove"})
        pending = json.loads(review.report_path.read_bytes())
        self.assertEqual(pending["pending_import"], [])
        self.assertEqual(pending["decisions"][item["id"]]["action"], "remove")
        self.assertEqual(pending["decisions"][item["id"]]["removed_card"]["author"], "绘师甲")
        self.assertFalse((directory / "C_livery").exists())
        self.assertTrue((directory / "header").exists())
        report = ReviewBatch(review.manifest_path).update()
        self.assertTrue(report["decisions"][item["id"]]["removal_complete"])
        self.assertFalse(directory.parent.exists())
        self.assertEqual(hashlib.sha256(download.read_bytes()).digest(), original_digest)

    def test_removed_legacy_card_is_recovered_from_its_original_download(self):
        original_name = self.first_target + " (2)"
        download = self.downloads / "nested.zip"
        archive = zip_bytes({f"{original_name}/{name}": data for name, data in self.first.items()})
        download.write_bytes(zip_bytes({"folder/inner.zip": archive}))
        original_digest = hashlib.sha256(download.read_bytes()).digest()
        review = self.review_batch()
        item, = review.update()["candidates"]
        report = review.update({"candidate_id": item["id"], "action": "remove"})
        report["decisions"][item["id"]].pop("removed_card")
        report["candidates"][0].pop("card")
        review.report_path.write_text(json.dumps(report), encoding="utf-8")

        report = ReviewBatch(review.manifest_path).update({"action": "complete_batch"})
        removed, = report["candidates"]
        self.assertEqual(removed["card"]["name"], "星空 v1")
        self.assertEqual(removed["card"]["author"], "绘师甲")
        self.assertEqual(removed["card"]["target_name"], original_name)
        self.assertFalse((review.batch / item["staged_path"]).exists())
        self.assertEqual(hashlib.sha256(download.read_bytes()).digest(), original_digest)

    def test_cached_vinyls_are_reused_and_files_are_still_revalidated(self):
        layers = [vinyl_group([vinyl_record(101)])]
        self.add_download("v1.zip", self.first_target, {**self.first, "C_livery": make_livery(layers)})
        saved = self.save / self.second_target
        write_livery(saved, {**self.second, "C_livery": make_livery(layers, state=1)})
        review = self.review_batch()

        with patch("review_liveries.decode_vinyl", wraps=decode_vinyl) as decoder:
            report = review.update({"action": "complete_batch"})
            item, = report["candidates"]
            self.assertEqual(item["comparisons"][0]["vinyl_similarity"]["score"], 100)
            self.assertEqual(decoder.call_count, 2)
            self.assertEqual(review.update(), report)
            self.assertEqual(decoder.call_count, 2)

            (saved / "C_livery").write_bytes(make_livery([vinyl_group([vinyl_record(102)])]))
            item, = review.update()["candidates"]
            self.assertEqual(item["comparisons"][0]["vinyl_similarity"]["score"], 0)
            self.assertEqual(decoder.call_count, 3)

            thumbnail = review.batch / item["staged_path"] / "bigThumb.webp"
            timestamp = thumbnail.stat()
            thumbnail.write_bytes(b"frost")
            os.utime(thumbnail, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
            item, = review.update()["candidates"]
            self.assertEqual(item["status"], "invalid_stage")
            self.assertEqual(decoder.call_count, 3)

    def test_generation_is_informational_and_versioned(self):
        records = [vinyl_record(101, bgra=i.to_bytes(4, "little")) for i in range(300)]
        self.add_download("generated.zip", self.first_target, {
            **self.first, "C_livery": make_livery([vinyl_group(records)]),
        })
        write_livery(self.save / self.second_target, self.second)
        review = self.review_batch()
        item, = review.update({"action": "complete_batch"})["candidates"]
        self.assertEqual(item["status"], "review")
        self.assertEqual(item["card"]["generation"]["status"], "possible")
        self.assertEqual(item["comparisons"][0]["card"]["generation"]["status"], "unknown")
        with patch("livery_generation.PARSER_VERSION", 93):
            report = review.update({"action": "approve", "candidate_id": item["id"]})
            self.assertEqual(report["candidates"][0]["card"]["generation"]["parser_version"], 93)
            self.assertEqual(len(report["pending_import"]), 1)
            self.assertNotIn("generation", report["pending_import"][0])
        self.assertNotIn("generation", review.report_path.read_text(encoding="utf-8"))

    def test_generation_survives_fingerprint_eviction(self):
        data = make_livery([vinyl_group([vinyl_record(101)])])
        self.add_download("one.zip", self.first_target, {**self.first, "C_livery": data})
        review = self.review_batch()
        with patch("review_liveries.VINYL_CACHE_ENTRIES", 0):
            initial = review.update()
            self.assertFalse(review.vinyl_cache.entries)
            with patch("livery_generation.GenerationInput.analyze", side_effect=AssertionError("duplicate scan")):
                self.assertEqual(review.update(), initial)

    def test_refresh_reuses_symmetric_scores_and_only_persists_review_state_changes(self):
        shared, extra = map(vinyl_record, (101, 102))
        self.add_download("v1.zip", self.first_target, {**self.first, "C_livery": make_livery([vinyl_group([shared])])})
        self.add_download("v2.zip", self.second_target,
                          {**self.second, "C_livery": make_livery([vinyl_group([shared, extra])])})
        review = self.review_batch()
        with patch("review_liveries.compare_vinyls", wraps=compare_vinyls) as compare:
            initial = review.update()
            first, second = initial["candidates"]
            forward, = first["comparisons"]
            backward, = second["comparisons"]
            self.assertEqual(compare.call_count, 1)
            self.assertEqual(forward["vinyl_similarity"]["candidate_layers"], 1)
            self.assertEqual(backward["vinyl_similarity"]["candidate_layers"], 2)
            self.assertEqual(forward["vinyl_similarity"]["score"], backward["vinyl_similarity"]["score"])
            self.assertFalse(review.report_path.exists())
            decided = review.update({"candidate_id": first["id"], "action": "skip"})
            self.assertEqual(compare.call_count, 1)

        saved = json.loads(review.report_path.read_bytes())
        self.assertEqual(set(saved), {*review.identity, "phase", "decisions", "pending_import"})
        with patch("review_liveries.write_report") as write:
            self.assertEqual(ReviewBatch(review.manifest_path).update(), decided)
            write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
