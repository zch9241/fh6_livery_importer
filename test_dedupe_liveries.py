import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dedupe_liveries import LiveryFiles, deduplicate_batch
from test_unpack_liveries import zip_bytes
from unpack_liveries import REQUIRED_FILES, scan_batch


def write_livery(directory: Path, contents: dict[str, bytes]) -> None:
    directory.mkdir(parents=True)
    for name, data in contents.items():
        (directory / name).write_bytes(data)


class ExactDeduplicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve(strict=True)
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()
        self.save = self.root / "ContainersRoot"
        self.save.mkdir()
        self.staging = self.root / "staging"
        self.original = {file: b"original" for file in REQUIRED_FILES}
        self.target = "Livery_0042_20261122142554"

    def add_download(self, name, target, files):
        (self.downloads / name).write_bytes(zip_bytes({f"{target}/{file}": data for file, data in files.items()}))

    def test_same_car_comparison_and_cleanup_scope(self):
        saved = self.save / "Livery_0042_20261114142554"
        write_livery(saved, self.original)
        write_livery(self.save / "Livery_0061_20261114142554", {"header": b"partial"})

        self.add_download("01 previously deferred.zip", self.target, self.original)
        old_manifest = scan_batch(self.downloads, self.staging)
        old_data = old_manifest.read_bytes()
        old_staged = old_manifest.parent / json.loads(old_data)["candidates"][0]["staged_path"]
        (self.downloads / "01 previously deferred.zip").unlink()

        self.add_download("02 existing.zip", self.target, self.original)
        for index, file in enumerate(REQUIRED_FILES, start=3):
            self.add_download(f"{index:02} {file}.zip", self.target, {**self.original, file: b"modified"})
        independent = "Livery_0060_20261122142554"
        self.add_download("06 keep.zip", independent, self.original)
        self.add_download("07 repeat.zip", "Livery_0060_20261122143554", self.original)
        self.add_download("08 partial save.zip", "Livery_0061_20261122142554", self.original)
        manifest = scan_batch(self.downloads, self.staging)
        manifest_data = manifest.read_bytes()

        report_path = deduplicate_batch(manifest, self.save)
        report_data = report_path.read_bytes()
        report = json.loads(report_data)
        self.assertTrue(report["cleanup_complete"])
        entries = report["candidates"]
        self.assertEqual([entry["status"] for entry in entries], [
            "duplicate_of_save", "review", "review", "review", "pending_import", "duplicate_in_batch", "review",
        ])
        self.assertEqual(entries[0]["save_directory"], saved.name)
        for entry, file in zip(entries[1:4], REQUIRED_FILES, strict=True):
            self.assertEqual(entry["same_car_save_directories"], [saved.name])
            self.assertEqual(set(entry["same_car_candidate_ids"]), {item["id"] for item in entries[1:4]} - {entry["id"]})
            staged = manifest.parent / entry["staged_path"]
            self.assertEqual((staged / file).read_bytes(), b"modified")
        self.assertEqual(entries[4]["source_archive"], "06 keep.zip")
        self.assertEqual(entries[5]["source_archive"], "07 repeat.zip")
        self.assertEqual(entries[5]["retained_candidate_id"], entries[4]["id"])
        self.assertEqual(entries[6]["same_car_save_directories"], ["Livery_0061_20261114142554"])
        for entry in (entries[0], entries[5]):
            self.assertFalse((manifest.parent / entry["staged_path"]).parent.exists())
        for file in REQUIRED_FILES:
            self.assertEqual((saved / file).read_bytes(), self.original[file])
            self.assertEqual((old_staged / file).read_bytes(), self.original[file])
            self.assertEqual((manifest.parent / entries[4]["staged_path"] / file).read_bytes(), self.original[file])
        self.assertEqual(manifest.read_bytes(), manifest_data)
        self.assertEqual(old_manifest.read_bytes(), old_data)
        self.assertFalse((old_manifest.parent / "dedupe.json").exists())
        self.assertEqual(deduplicate_batch(manifest, self.save).read_bytes(), report_data)

    def test_matching_sizes_and_digests_still_require_matching_bytes(self):
        left = self.root / "left"
        right = self.root / "right"
        write_livery(left, self.original)
        write_livery(right, {**self.original, "header": b"modified"})
        left_files = LiveryFiles(left)
        right_files = LiveryFiles(right)
        right_files.sha256 = left_files.sha256
        self.assertEqual(left_files.sizes, right_files.sizes)
        self.assertFalse(left_files.matches(right_files))

    def test_unpack_and_dedupe_in_one_command(self):
        self.add_download("first.zip", self.target, self.original)
        self.add_download("second.zip", self.target, self.original)
        script = Path(__file__).with_name("dedupe_liveries.py")
        offline_game = ("import runpy, sys; from unittest.mock import patch; sys.argv.pop(0);\n"
                        "with patch('import_liveries.game_running', return_value=False):\n"
                        "    runpy.run_path(sys.argv[0], run_name='__main__')")
        result = subprocess.run([
            sys.executable, "-B", "-c", offline_game, str(script), "--source", str(self.downloads),
            "--staging-root", str(self.staging), "--save-root", str(self.save), "--save-copy",
        ], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Candidates staged: 2", result.stdout)
        self.assertIn("duplicate_in_batch: 1", result.stdout)
        batch, = self.staging.iterdir()
        report = json.loads((batch / "dedupe.json").read_bytes())
        self.assertTrue(report["cleanup_complete"])
        retained, duplicate = report["candidates"]
        self.assertEqual(duplicate["retained_candidate_id"], retained["id"])
        self.assertTrue((batch / retained["staged_path"]).is_dir())
        self.assertFalse((batch / duplicate["staged_path"]).exists())

    def test_interrupted_cleanup_can_be_retried(self):
        self.add_download("first.zip", self.target, self.original)
        self.add_download("second.zip", self.target, self.original)
        manifest = scan_batch(self.downloads, self.staging)
        candidate = json.loads(manifest.read_bytes())["candidates"][1]
        directory = manifest.parent / candidate["staged_path"]
        unlink = Path.unlink

        def interrupted_unlink(path, *, missing_ok=False):
            if path == directory / "C_livery":
                raise PermissionError("simulated interruption")
            return unlink(path, missing_ok=missing_ok)

        with patch.object(Path, "unlink", interrupted_unlink):
            with self.assertRaisesRegex(PermissionError, "simulated interruption"):
                deduplicate_batch(manifest, self.save)

        report_path = manifest.parent / "dedupe.json"
        self.assertFalse(json.loads(report_path.read_bytes())["cleanup_complete"])
        self.assertFalse((directory / "bigThumb.webp").exists())
        self.assertTrue((directory / "C_livery").exists())
        self.assertEqual(deduplicate_batch(manifest, self.save), report_path)
        self.assertTrue(json.loads(report_path.read_bytes())["cleanup_complete"])
        self.assertFalse(directory.parent.exists())

    def test_edited_and_redirected_stage_paths_are_rejected(self):
        self.add_download("first.zip", self.target, self.original)
        self.add_download("second.zip", self.target, self.original)
        manifest = scan_batch(self.downloads, self.staging)
        payload = json.loads(manifest.read_bytes())
        first, second = payload["candidates"]
        edited = manifest.parent / second["staged_path"] / "header"
        edited.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "differ from the original manifest"):
            deduplicate_batch(manifest, self.save)
        self.assertEqual(edited.read_bytes(), b"modified")

        second["staged_path"] = first["staged_path"]
        manifest.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid candidate"):
            deduplicate_batch(manifest, self.save)
        self.assertEqual((manifest.parent / first["staged_path"] / "header").read_bytes(), self.original["header"])
        self.assertFalse((manifest.parent / "dedupe.json").exists())


if __name__ == "__main__":
    unittest.main()
