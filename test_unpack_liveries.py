import hashlib
import io
import json
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from unpack_liveries import REQUIRED_FILES, UnpackBudget, UnpackLimits, preflight_members, run_extractor, scan_batch


def zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, contents in entries.items():
            archive.writestr(name, contents)
    return buffer.getvalue()


class BatchScanTests(unittest.TestCase):
    def test_nested_duplicate_collision_and_previous_batch(self):
        target = "Livery_0042_20261122142554"
        raw_name = f"{target} (2)"
        other = "Livery_0060_20261122142554"
        base = {name: name.encode() for name in REQUIRED_FILES}
        different = {**base, "header": b"different header"}

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "downloads"
            legacy = source / "result" / other
            legacy.mkdir(parents=True)
            for name, contents in base.items():
                (legacy / name).write_bytes(contents)

            deferred = source / f"{other}.zip"
            deferred.write_bytes(zip_bytes(base))
            old_manifest = scan_batch(source, source / "old-staging")
            old_report = json.loads(old_manifest.read_text(encoding="utf-8"))
            self.assertEqual([item["target_name"] for item in old_report["candidates"]], [other])
            self.assertEqual(old_report["candidates"][0]["directory_path"], ".")
            deferred.unlink()

            nested = zip_bytes({f"包装/{raw_name}/{name}": data for name, data in base.items()})
            outer = source / "下载.zip"
            outer.write_bytes(zip_bytes({"内层/涂装.zip": nested}))
            (source / "copies").mkdir()
            shutil.copyfile(outer, source / "copies" / "重复.zip")
            (source / "新版.zip").write_bytes(zip_bytes({
                f"{target}/{name}": data for name, data in different.items()
            }))

            manifest = scan_batch(source, source / "new-staging")
            report = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["archives_scanned"], 5)
            self.assertEqual(len(report["candidates"]), 3)
            candidates = {entry["source_archive"]: entry for entry in report["candidates"]}
            self.assertEqual(set(candidates), {"下载.zip", "copies/重复.zip", "新版.zip"})

            for archive, entry in candidates.items():
                is_nested = archive != "新版.zip"
                self.assertEqual(entry["nested_archives"], ["内层/涂装.zip"] if is_nested else [])
                self.assertEqual(entry["directory_path"], f"包装/{raw_name}" if is_nested else target)
                self.assertEqual(entry["original_name"], raw_name if is_nested else target)
                self.assertEqual(entry["target_name"], target)
                self.assertEqual(entry["carid"], "0042")
                staged_dir = manifest.parent / entry["staged_path"]
                self.assertEqual(staged_dir.name, target)
                self.assertEqual({path.name for path in staged_dir.iterdir()}, set(REQUIRED_FILES))
                for name, expected in (base if is_nested else different).items():
                    self.assertEqual((staged_dir / name).read_bytes(), expected)
                    self.assertEqual(entry["sha256"][name], hashlib.sha256(expected).hexdigest())

            self.assertEqual(len({entry["staged_path"] for entry in candidates.values()}), 3)
            self.assertEqual(old_report, json.loads(old_manifest.read_text(encoding="utf-8")))

    def test_incomplete_liveries_report_missing_files_without_rejecting_wrapped_packages(self):
        target = "Livery_0042_20261122142554"
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "downloads"
            directory = source / target
            directory.mkdir(parents=True)
            (directory / "header").write_bytes(b"header")
            (source / f"{target}.zip").write_bytes(zip_bytes({"C_livery": b"body"}))
            (source / f"{target} (2).zip").write_bytes(zip_bytes({
                f"{target}/{name}": b"data" for name in REQUIRED_FILES
            }))
            manifest = scan_batch(source, Path(temporary) / "staging")
            report = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(len(report["candidates"]), 1)
            self.assertEqual(len(report["errors"]), 2)
            for issue in report["errors"]:
                self.assertEqual(issue["code"], "invalid_livery")
                self.assertIn("缺少 bigThumb.webp", issue["message"])

    def test_corrupt_archive_is_recorded_and_valid_package_still_stages(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "downloads"
            source.mkdir()
            good = "Livery_0060_20261122142554.zip"
            (source / good).write_bytes(zip_bytes({name: b"original" for name in REQUIRED_FILES}))
            (source / "broken.zip").write_bytes(b"invalid archive")

            manifest = scan_batch(source, Path(temporary) / "staging")
            report = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual([entry["source_archive"] for entry in report["candidates"]], [good])
            self.assertEqual([entry["source_archive"] for entry in report["errors"]], ["broken.zip"])

    def test_batch_limits_cover_nested_output_and_preserve_completed_candidates(self):
        names = ("Livery_0001_20261122142554", "Livery_0002_20261122142554", "Livery_0003_20261122142554")
        files = dict.fromkeys(REQUIRED_FILES, b"12345678")
        nested = zip_bytes({"inner.zip": zip_bytes({f"{names[1]}/{name}": data for name, data in files.items()})})
        inner_size = len(zipfile.ZipFile(io.BytesIO(nested)).read("inner.zip"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "downloads"
            source.mkdir()
            (source / f"{names[0]}.zip").write_bytes(zip_bytes(files))
            (source / f"{names[1]}.zip").write_bytes(nested)
            (source / f"{names[2]}.zip").write_bytes(zip_bytes(files))
            for limits in (UnpackLimits(max_bytes=inner_size + 30), UnpackLimits(max_files=4)):
                with self.subTest(limits=limits):
                    manifest = scan_batch(source, root / "staging", limits=limits)
                    report = json.loads(manifest.read_bytes())
                    self.assertEqual(report["archives_scanned"], 3)
                    self.assertEqual([entry["target_name"] for entry in report["candidates"]], [names[0]])
                    self.assertEqual([entry["code"] for entry in report["errors"]], ["budget_exceeded", "archive_skipped"])
                    self.assertEqual(report["errors"][0]["nested_archives"], ["inner.zip"])
                    self.assertEqual(report["errors"][1]["source_archive"], f"{names[2]}.zip")
                    self.assertEqual(sorted(path.name for path in manifest.parent.iterdir()), ["candidates", "manifest.json"])

            manifest = scan_batch(source, root / "staging", limits=UnpackLimits(max_depth=1))
            report = json.loads(manifest.read_bytes())
            self.assertEqual([entry["target_name"] for entry in report["candidates"]], [names[0], names[2]])
            self.assertEqual(report["errors"][0]["code"], "depth_limit")
            self.assertEqual(report["errors"][0]["nested_archives"], ["inner.zip"])

    def test_external_extractor_timeout_stops_the_child_process(self):
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryFile() as log:
            marker = Path(temporary) / "survived"
            command = [sys.executable, "-c", "import sys,time; time.sleep(30); open(sys.argv[1], 'w').close()", str(marker)]
            start = time.monotonic()
            with self.assertRaisesRegex(ValueError, "超过 1 秒"):
                run_extractor(command, log, start + 1, 1, lambda: None)
            self.assertLess(time.monotonic() - start, 15)
            self.assertFalse(marker.exists())

    def test_external_preflight_reads_paths_in_the_windows_code_page(self):
        listing = io.BytesIO(" -rw-r--r--  0 0 0 12 11月 25 12:00 包装文件夹/涂装".lstrip().encode("cp936") + b"\n")
        with tempfile.TemporaryDirectory() as temporary, patch("unpack_liveries.locale.getencoding", return_value="cp936"):
            budget = UnpackBudget(UnpackLimits(max_bytes=11))
            with self.assertRaisesRegex(ValueError, "展开字节上限"):
                preflight_members(listing, budget, Path(temporary))


if __name__ == "__main__":
    unittest.main()
