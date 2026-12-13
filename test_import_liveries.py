import json
import os
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from dedupe_liveries import deduplicate_batch, write_report
from import_liveries import rename_new, snapshot
from livery_metadata import checked_header
from livery_paths import ImportBlocked, describe_save, detect_saves
from livery_positions import read_game_layout
from livery_settings import SettingsStore
from livery_vinyls import verify_livery_author
from review_liveries import ReviewBatch, start_full_batch
from save_author_tools import SaveAuthorTool
from test_dedupe_liveries import write_livery
from test_review_liveries import make_header, make_livery, vinyl_group, vinyl_record
from test_unpack_liveries import zip_bytes
from unpack_liveries import scan_batch
from wheel_navigator_service import record_location_completion


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("livery_metadata.online_car_names", return_value={}))
        self.enterContext(patch("import_liveries.game_running", return_value=False))
        self.enterContext(patch("review_liveries.game_running", return_value=False))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve(strict=True)
        settings_environment = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local")})
        settings_environment.start()
        self.addCleanup(settings_environment.stop)
        self.pgs = self.root / "XboxGames" / "GameSave" / "pgs"
        self.account = self.pgs / "u_test_account"
        self.save = self.account / "724" / "ContainersRoot"
        self.save.mkdir(parents=True)
        self.current = self.account / "current"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.current), str(self.save.parent)],
                           check=True, capture_output=True)
            self.addCleanup(self.remove_current)
        else:
            self.current.symlink_to(self.save.parent, target_is_directory=True)
        (self.account / "empty").mkdir()
        self.settings = self.account / "724.json"
        self.settings.write_bytes(b"account metadata")
        self.sync = self.pgs / f"t_{self.account.name[2:]}_sync"
        self.backups = self.root / "backup"
        self.files = {"header": make_header("星空"), "C_livery": b"paint", "bigThumb.webp": b"thumb"}

    def remove_current(self):
        if self.current.is_junction():
            self.current.rmdir()

    def target(self, number):
        return f"Livery_{number:04d}_20261122142554"

    def prepare(self, *cars, full=False, backup_root=None, similarity_threshold=80):
        downloads = self.root / ("downloads-" + "-".join(map(str, cars)))
        downloads.mkdir()
        for number in cars:
            (downloads / f"{number}.zip").write_bytes(zip_bytes({
                f"{self.target(number)}/{name}": content for name, content in self.files.items()
            }))
        backup_root = self.backups if backup_root is None else backup_root
        if full:
            manifest = start_full_batch(
                downloads, self.root / "staging", self.current / "ContainersRoot", backup_root,
                similarity_threshold=similarity_threshold,
            )
        else:
            manifest = scan_batch(downloads, self.root / "staging")
            deduplicate_batch(manifest, self.current / "ContainersRoot")
        review = ReviewBatch(manifest, backup_root=backup_root)
        review.update({"action": "complete_batch"})
        review.update({"action": "open_metadata"})
        return review, review.update({"action": "open_import"})

    def reopen(self, review):
        return ReviewBatch(review.manifest_path, backup_root=self.backups)

    def commit(self, review, report):
        return review.update({"action": "commit_import", "confirmed": True,
                              "plan_token": report["import"]["plan_token"]})

    def restore_preview(self, review, kind, candidate_id=None):
        result = review.update({"action": "preview_restore", "restore_kind": kind, "candidate_id": candidate_id})
        self.assertIn("restore_preview", result, result.get("import_notice"))
        return result["restore_preview"]

    def restore(self, review, preview):
        return review.update({"action": "commit_restore", "restore_kind": preview["action"],
                              "candidate_id": preview.get("candidate_id"), "confirmed": True,
                              "token": preview["token"]})

    def test_save_validation_rejects_photos_broken_links_and_overlapping_paths(self):
        downloads = self.root / "downloads"
        downloads.mkdir()
        staging = self.root / "staging"
        photos = self.root / "Photos"
        photos.mkdir()
        with self.assertRaisesRegex(ImportBlocked, "ContainersRoot"):
            start_full_batch(downloads, staging, photos, self.backups, save_copy=True)
        with self.assertRaisesRegex(ImportBlocked, "独立目录"):
            start_full_batch(downloads, downloads / "staging", self.current / "ContainersRoot", self.backups)
        with self.assertRaisesRegex(ImportBlocked, "独立目录"):
            start_full_batch(downloads, self.account / "staging", self.current / "ContainersRoot", self.backups)
        with self.assertRaisesRegex(ImportBlocked, "独立目录"):
            start_full_batch(self.account / "empty", staging, self.current / "ContainersRoot", self.backups)
        with self.assertRaisesRegex(ImportBlocked, "不能作为独立"):
            describe_save(self.save, copy=True)
        self.save.parent.rename(self.account / "725")
        with self.assertRaisesRegex(ImportBlocked, "暂不可读取"):
            start_full_batch(downloads, staging, self.current / "ContainersRoot", self.backups)
        self.assertFalse(staging.exists())
        self.assertFalse(self.backups.exists())

    def test_scan_accepts_a_verified_account_and_rejects_an_outside_junction(self):
        account_path = self.current / "ContainersRoot"
        with patch.dict(os.environ, {"SystemDrive": str(self.root)}), patch("livery_paths.fixed_drives", return_value=[]):
            candidates, checked = detect_saves(account_path)
            if os.name == "nt":
                found, _ = detect_saves()
                self.assertEqual(found, candidates)
        self.assertEqual(checked[0], account_path)
        self.assertEqual([candidate.root for candidate in candidates], [self.save])

        outside = self.root / "outside"
        (outside / "ContainersRoot").mkdir(parents=True)
        if os.name == "nt":
            self.remove_current()
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.current), str(outside)],
                           check=True, capture_output=True)
        else:
            self.current.unlink()
            self.current.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ImportBlocked, "账号外"):
            describe_save(account_path).active_root()

    def test_empty_explicit_save_copy_is_backed_up_and_restored_at_its_own_root(self):
        copy = self.root / "copy" / "ContainersRoot"
        copy.mkdir(parents=True)
        sibling = copy.parent / "keep.txt"
        sibling.write_bytes(b"keep")
        downloads = self.root / "downloads-copy"
        downloads.mkdir()
        (downloads / "42.zip").write_bytes(zip_bytes({
            f"{self.target(42)}/{name}": contents for name, contents in self.files.items()
        }))
        with self.assertRaisesRegex(ImportBlocked, "显式"):
            start_full_batch(downloads, self.root / "staging", copy, self.backups)
        manifest = start_full_batch(downloads, self.root / "staging", copy, self.backups, save_copy=True)
        review = ReviewBatch(manifest)
        review.update({"action": "complete_batch"})
        review.update({"action": "open_metadata"})
        self.commit(review, review.update({"action": "open_import"}))
        comparison = self.restore_preview(review, "compare")
        self.assertEqual(Path(comparison["target"]), copy)
        self.assertEqual(comparison["changes"], [{"path": self.target(42), "change": "added"}])
        preview = self.restore_preview(review, "full")
        self.assertEqual(Path(preview["target"]), copy)
        result = self.restore(review, preview)
        self.assertFalse(result["import_notice"]["error"], result["import_notice"])
        self.assertEqual(list(copy.iterdir()), [])
        self.assertEqual(sibling.read_bytes(), b"keep")

    def test_legacy_batch_bound_to_an_arbitrary_folder_cannot_be_reopened_for_writes(self):
        downloads = self.root / "downloads"
        downloads.mkdir()
        photos = self.root / "Photos"
        photos.mkdir()
        manifest = scan_batch(downloads, self.root / "staging")
        deduplicate_batch(manifest, photos)
        with self.assertRaisesRegex(ImportBlocked, "ContainersRoot"):
            ReviewBatch(manifest)

    def test_batch_binding_survives_changed_settings_before_first_import(self):
        original, report = self.prepare(42, full=True, similarity_threshold=35)
        store = SettingsStore()
        saved = store.load()
        store.save(replace(saved.settings, backup_root=self.root / "new-backup", similarity_threshold=91), saved.revision)
        reopened = ReviewBatch(original.manifest_path)
        opened_report = reopened.update()
        self.assertEqual(opened_report["similarity_threshold"], 35)
        self.assertEqual(opened_report["backup_manifest"], report["backup_manifest"])
        result = self.commit(reopened, opened_report)
        self.assertFalse(result["import_notice"]["error"], result["import_notice"])
        self.assertEqual(result["import"]["backup_manifest"], report["backup_manifest"])

    def test_settings_keep_corrupt_file_and_reject_stale_or_invalid_saves(self):
        store = SettingsStore()
        defaults = store.load()
        first = store.save(replace(defaults.settings, similarity_threshold=35), defaults.revision)
        changed = store.save(replace(first.settings, key_hold_ms=25), first.revision)
        reverted = store.save(first.settings, changed.revision)
        with self.assertRaisesRegex(ValueError, "另一个页面"):
            store.save(changed.settings, first.revision)
        with self.assertRaisesRegex(ValueError, "超出范围"):
            store.save(replace(reverted.settings, similarity_threshold=101), reverted.revision)
        self.assertEqual(store.load().settings, first.settings)
        store.path.write_bytes(b"{broken")
        corrupt = store.load()
        self.assertEqual(corrupt.settings, defaults.settings)
        self.assertIsNotNone(corrupt.warning)
        self.assertEqual(store.path.read_bytes(), b"{broken")

    def test_next_locate_reads_changed_key_timing_from_settings(self):
        review, plan = self.prepare(42)
        original = self.commit(review, plan)["game_locations"]
        self.assertFalse(original["simulated_navigation"])
        store = SettingsStore()
        saved = store.load()
        store.save(replace(saved.settings, key_hold_ms=27, key_gap_ms=74, simulated_navigation=True), saved.revision)
        updated = review.locations_from_history(known_revision=original["revision"])
        self.assertTrue(updated["unchanged"])
        self.assertTrue(updated["simulated_navigation"])
        self.assertEqual((updated["key_hold_ms"], updated["key_gap_ms"]), (27, 74))
        with patch("review_liveries.send_game_keys", return_value=0) as send_keys:
            review.locate_in_game({"target_name": self.target(42), "row": 1, "column": 1, "total_columns": 1})
        send_keys.assert_called_once_with([], hold_ms=27, gap_ms=74)

    def test_author_tool_change_keeps_imported_target_locatable(self):
        author = {"name": "绘师乙", "identity": "1111111111111111"}
        identity = bytes.fromhex(author["identity"])
        self.files["C_livery"] = make_livery([])
        write_livery(self.save / self.target(99), {
            **self.files, "header": make_header("已有涂装", author["name"], identity=identity, carid=99),
            "C_livery": make_livery([], identity=identity),
        })
        review, plan = self.prepare(42)
        imported = self.commit(review, plan)["game_locations"]["imported"][0]
        tool = SaveAuthorTool(review.importer.location, self.backups)
        key = next(row["id"] for row in tool.list()["rows"] if row["directory"] == self.target(42))
        session = tool.open("author-" + uuid4().hex, lambda *_args, **_details: None)
        preview = tool.preview(key, "change", author, session=session)
        tool.start(preview["id"], preview["token"], key, "change", author, lambda *_args, **_details: None,
                   session=session)
        changed = review.locations_from_history()["imported"][0]
        self.assertEqual(changed["position"], imported["position"])
        self.assertEqual(changed["author"], author["name"])
        (self.save / self.target(42) / "bigThumb.webp").write_bytes(b"replaced")
        updated_thumbnail = review.locations_from_history()["imported"][0]
        self.assertEqual(updated_thumbnail["position"], imported["position"])
        self.assertNotIn("error", updated_thumbnail)
        self.assertIn({"path": "bigThumb.webp", "change": "modified"}, updated_thumbnail["file_changes"])

    def test_account_lock_and_interrupted_restore_are_shared_across_backup_roots(self):
        first, report = self.prepare(42, full=True)
        self.commit(first, report)
        second_backup = self.root / "other-backup"
        second, _ = self.prepare(43, full=True, backup_root=second_backup)
        self.assertNotEqual(first.importer.backup_root, second.importer.backup_root)
        with first.importer.locked_account():
            with self.assertRaisesRegex(ImportBlocked, "另一次操作"):
                with second.importer.locked_account():
                    self.fail("The same account lock was acquired twice")

        def interrupt(source, target):
            if source.name == "replacement":
                raise KeyboardInterrupt
            rename_new(source, target)

        preview = self.restore_preview(first, "full")
        with patch("restore_liveries.rename_new", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.restore(first, preview)
        self.assertFalse(self.account.exists())
        second = ReviewBatch(second.manifest_path)
        self.assertTrue(second.update()["import"]["restore"]["pending"])
        result = second.update({"action": "resume_restore", "confirmed": True})
        self.assertFalse(result["import_notice"]["error"], result["import_notice"])
        self.assertFalse(result["import"]["restore"]["pending"])
        self.assertFalse((self.save / self.target(42)).exists())
        self.assertEqual(first.update()["import"]["entries"][0]["status"], "reverted")

    def test_full_runs_make_independent_backups_before_import(self):
        write_livery(self.save / self.target(99), self.files)
        before, _ = snapshot(self.account, allow_links=True)
        first, report = self.prepare(42, full=True)
        self.assertTrue(report["import"]["backup_exists"])
        self.assertEqual(Path(report["backup_manifest"]).parent, first.importer.backup)
        self.assertFalse((self.save / self.target(42)).exists())
        result = self.commit(first, report)
        self.assertEqual([entry["status"] for entry in result["import"]["entries"]], ["committed"])
        backup = Path(result["import"]["backup_manifest"])
        original_manifest = backup.read_bytes()
        self.assertEqual(json.loads(original_manifest)["entries"], before)
        self.assertEqual(before["current"]["relative_target"], "724")
        self.assertEqual((backup.parent / "files" / "724.json").read_bytes(), self.settings.read_bytes())
        self.assertTrue((backup.parent / "files" / "empty").is_dir())
        self.assertFalse((backup.parent / "files" / "724" / "ContainersRoot" / self.target(42)).exists())

        second, report = self.prepare(43, full=True)
        self.assertTrue(report["import"]["backup_exists"])
        incremental = self.commit(second, report)
        second_backup = Path(incremental["import"]["backup_manifest"])
        self.assertNotEqual(second_backup, backup)
        self.assertEqual(second_backup.parent, second.importer.backup)
        self.assertTrue((second_backup.parent / "files" / "724" / "ContainersRoot" / self.target(42)).is_dir())
        self.assertEqual(backup.read_bytes(), original_manifest)
        for car in (42, 43, 99):
            self.assertEqual({name: (self.save / self.target(car) / name).read_bytes() for name in self.files},
                             self.files)
        self.assertEqual(self.reopen(first).update()["pending_import"], [])

    def test_backup_io_failure_or_changed_source_prevents_every_write(self):
        review, report = self.prepare(42, 43)
        with patch("import_liveries.shutil.copyfile", side_effect=OSError("backup disk full")):
            failed = self.commit(review, report)
        self.assertIn("backup disk full", failed["import_notice"]["text"])
        self.assertEqual(list(self.save.iterdir()), [])
        self.assertFalse(review.importer.backup.exists())

        with (patch("import_liveries.shutil.copyfile", side_effect=OSError("backup disk full")),
              patch("unpack_liveries.BatchScanner.scan_directory") as scan):
            with self.assertRaisesRegex(OSError, "backup disk full"):
                self.prepare(99, full=True)
            scan.assert_not_called()

        original_copy = shutil.copyfile

        def copy_then_change(source, target):
            original_copy(source, target)
            if source == self.settings:
                self.settings.write_bytes(b"changed during backup")

        with patch("import_liveries.shutil.copyfile", side_effect=copy_then_change):
            changed = self.commit(review, failed)
        self.assertIn("备份期间存档发生变化", changed["import_notice"]["text"])
        self.assertEqual(list(self.save.iterdir()), [])
        self.assertFalse(review.importer.backup.exists())

    def test_corrupt_backup_blocks_only_its_own_batch(self):
        first, report = self.prepare(42, full=True)
        (first.importer.backup / "files" / "724.json").write_bytes(b"corrupt")
        result = self.commit(first, report)
        self.assertIn("全量备份校验失败", result["import_notice"]["text"])
        second, report = self.prepare(43, full=True)
        self.assertFalse(self.commit(second, report)["import_notice"]["error"])
        self.assertEqual({entry.name for entry in self.save.iterdir()}, {self.target(43)})

    def test_reopening_a_legacy_batch_restores_the_recorded_first_backup(self):
        review, report = self.prepare(42)
        self.assertFalse(self.commit(review, report)["import_notice"]["error"])
        importer = review.importer
        importer.backup.rename(importer.account_backup)
        manifest = importer.account_backup / "manifest.json"
        backup = json.loads(manifest.read_bytes())
        del backup["batch_id"], backup["save_root"]
        write_report(manifest, backup)
        journal = importer.load()
        journal["backup_manifest"] = str(manifest)
        write_report(importer.journal_path, journal)

        reopened = self.reopen(review)
        self.assertTrue(reopened.update()["import"]["legacy_backup"])
        preview = self.restore_preview(reopened, "full")
        self.assertEqual(preview["backup_manifest"], str(manifest))
        self.assertFalse(self.restore(reopened, preview)["import_notice"]["error"])
        self.assertFalse((self.save / self.target(42)).exists())

    def test_matching_sync_directory_blocks_files_and_subdirectories_including_stale_confirmation(self):
        review, report = self.prepare(42)
        self.sync.mkdir()
        (self.sync / "transferring").mkdir()
        stale = self.commit(review, report)
        self.assertIn("正在同步", stale["import_notice"]["text"])
        self.assertIn(str(self.sync), stale["import"]["blocked"])
        self.assertFalse(review.importer.backup.exists())
        self.assertEqual(list(self.save.iterdir()), [])

        (self.sync / "transferring").rmdir()
        (self.sync / "marker").write_bytes(b"")
        blocked = review.update()
        self.assertIn("正在同步", blocked["import"]["blocked"])
        self.assertTrue(self.commit(review, blocked)["import_notice"]["error"])
        self.assertEqual(list(self.save.iterdir()), [])
        (self.sync / "marker").unlink()
        self.assertIn("正在同步", review.update()["import"]["blocked"])
        self.sync.rmdir()
        unrelated = self.pgs / "t_another_account"
        unrelated.mkdir()
        self.assertIn(str(unrelated), review.update()["import"]["blocked"])
        unrelated.rmdir()
        self.assertIsNone(review.update()["import"]["blocked"])
        self.assertFalse(self.commit(review, blocked)["import_notice"]["error"])

    def test_sync_starting_after_copy_prevents_publish(self):
        review, report = self.prepare(42)
        verify = review.importer.verify_livery

        def start_sync(directory, digests):
            verify(directory, digests)
            self.sync.mkdir()
            (self.sync / "pending").touch()

        with patch.object(review.importer, "verify_livery", side_effect=start_sync):
            blocked = self.commit(review, report)
        self.assertIn("正在同步", blocked["import_notice"]["text"])
        self.assertEqual(list(self.save.iterdir()), [])
        (self.sync / "pending").unlink()
        self.sync.rmdir()
        reopened = self.reopen(review)
        resumed = self.commit(reopened, reopened.update())
        self.assertEqual([item["status"] for item in resumed["import"]["entries"]], ["committed"])
        self.assertEqual(list(self.backups.glob(".fh6-import-*")), [])

    def test_sync_starting_between_entries_leaves_only_prior_commit(self):
        review, report = self.prepare(42, 43)
        record = review.importer.record

        def start_sync(journal, entry, status, **details):
            record(journal, entry, status, **details)
            if status == "committed":
                self.sync.mkdir()
                (self.sync / "pending").touch()

        with patch.object(review.importer, "record", side_effect=start_sync):
            partial = self.commit(review, report)
        self.assertIn("本次已导入 1 份", partial["import_notice"]["text"])
        self.assertEqual(partial["import_notice"]["file_changes"], {
            "target": str(self.save),
            "changes": [{"path": f"{self.target(42)}/{name}", "change": "added"} for name in sorted(self.files)],
        })
        self.assertIn("正在同步", partial["import_notice"]["text"])
        self.assertEqual([item["target_name"] for item in partial["pending_import"]], [self.target(43)])
        self.assertEqual({item.name for item in self.save.iterdir()}, {self.target(42)})
        self.assertEqual(partial["game_locations"]["imported"][0]["position"], {"row": 1, "column": 1})
        (self.sync / "pending").unlink()
        self.assertEqual([item["target_name"] for item in review.update()["game_locations"]["imported"]],
                         [self.target(42)])

    def test_locations_follow_full_viewer_layout_and_refresh_after_old_version_removal(self):
        first = "Livery_021_20261122142554"
        old = "Livery_0042_20261022142554"
        steam = "Livery_999_m0_20261122142554"
        last = "Livery_1000_20261122142554"
        (self.save / first).mkdir()  # Incomplete entries still occupy a position in Viewer.
        write_livery(self.save / old, {**self.files, "header": make_header("旧版")})
        for part in ("header", "bigThumb.webp", "C_livery"):
            (self.save / f"{steam}.{part}").touch()
        (self.save / last).mkdir()
        (self.save / "SoulBoundLivery_0020_20261122142554").mkdir()
        (self.save / "BaseLivery_0020_20261122142554").mkdir()
        (self.save / "Livery_0012_20261122142554 (1)").mkdir()

        review, report = self.prepare(42)
        review.car_names[42] = "测试车型"
        review.update({"action": "reopen_metadata"})
        saved, = review.update({"action": "reopen_save"})["candidates"]
        digest = saved["comparisons"][0]["card"]["sha256"]
        review.update({"action": "approve", "candidate_id": "000001", "old_directory": old, "old_sha256": digest})
        review.update({"action": "open_metadata"})
        report = review.update({"action": "open_import"})
        self.assertNotIn("game_locations", report)

        result = self.commit(review, report)["game_locations"]
        target = self.target(42)
        self.assertEqual(read_game_layout(self.save), (3, {
            first: (1, 1), old: (2, 1), target: (1, 2), steam: (2, 2), last: (1, 3),
        }))
        self.assertEqual(result["total_columns"], 3)
        self.assertEqual(len(result["imported"]), 1)
        imported = result["imported"][0]
        self.assertEqual(imported["position"], {"row": 1, "column": 2})
        self.assertEqual((imported["target_name"], imported["name"], imported["car_name"]), (target, "星空", "测试车型"))
        self.assertEqual(review.thumbnail("save", target), self.files["bigThumb.webp"])
        self.assertTrue(imported["thumbnail"].startswith(f"thumb/save/{target}?v="))
        self.assertEqual(len(result["old_versions"]), 1)
        self.assertEqual(result["old_versions"][0]["name"], "旧版")
        self.assertEqual(result["old_versions"][0]["position"], {"row": 2, "column": 1})
        self.assertEqual(review.importer.load()["entries"]["000001"]["old_sha256"], digest)
        locate = {"kind": "old_versions", "candidate_id": "000001", "target_name": old,
                  "row": 2, "column": 1, "total_columns": 3}
        store = SettingsStore()
        saved_settings = store.load()
        store.save(replace(saved_settings.settings, simulated_navigation=True), saved_settings.revision)
        with patch("review_liveries.send_game_keys", return_value=1) as keys:
            review.locate_in_game(locate)
            keys.assert_called_once()
        (self.save / old / "bigThumb.webp").write_bytes(b"same name, different thumbnail")
        with patch("review_liveries.send_game_keys") as keys:
            with self.assertRaisesRegex(ValueError, "三件套摘要不符"):
                self.reopen(review).locate_in_game(locate)
            keys.assert_not_called()

        legacy = review.importer.load()
        legacy["entries"]["000001"].pop("old_sha256")
        write_report(review.importer.journal_path, legacy, durable=True)
        card, = self.reopen(review).update(history_only=True)["game_locations"]["old_versions"]
        self.assertIsNone(card["position"])
        self.assertIn("手动核对", card["error"])
        with patch("review_liveries.send_game_keys") as keys:
            with self.assertRaisesRegex(ValueError, "缺少完整"):
                review.locate_in_game(locate)
            keys.assert_not_called()
        legacy["entries"]["000001"]["old_sha256"] = digest
        write_report(review.importer.journal_path, legacy, durable=True)

        shutil.rmtree(self.save / old)
        locate_imported = {**locate, "kind": "imported", "target_name": target, "row": 1, "column": 2}
        with patch("review_liveries.send_game_keys") as keys:
            for choice, reason in ((locate, "已找不到"), (locate_imported, "位置已变化")):
                with self.subTest(kind=choice["kind"]):
                    with self.assertRaisesRegex(ValueError, reason + ".*刷新位置"):
                        review.locate_in_game(choice)
            keys.assert_not_called()
        refreshed = self.reopen(review).update()["game_locations"]
        self.assertEqual(refreshed["total_columns"], 2)
        self.assertEqual(refreshed["imported"][0]["position"], {"row": 2, "column": 1})
        self.assertIsNone(refreshed["old_versions"][0]["position"])
        self.assertIn("已找不到", refreshed["old_versions"][0]["error"])
        self.assertNotEqual(result["revision"], refreshed["revision"])
        self.assertTrue(review.locations_from_history(known_revision=refreshed["revision"])["unchanged"])
        saved_settings = store.load()
        store.save(replace(saved_settings.settings, dynamic_compensation=False), saved_settings.revision)
        with (patch("review_liveries.game_running", return_value=True),
              patch("review_liveries.start_overlay", return_value={"message": "定位", "session": "test"}) as overlay):
            response = review.locate_in_game({**locate_imported, "method": "wheel"})
        self.assertEqual(response["session"], "test")
        self.assertIs(overlay.call_args.kwargs["dynamic_compensation"], False)
        self.assertEqual(overlay.call_args.args[4]["row"], 2)
        self.assertEqual(overlay.call_args.args[4]["column"], 1)
        record_location_completion(**overlay.call_args.kwargs["completion"], session=response["session"])
        status = self.reopen(review).locations_from_history(known_revision=refreshed["revision"])
        self.assertTrue(status["unchanged"])
        self.assertEqual(status["completed"][refreshed["imported"][0]["completion_key"]], response["session"])
        self.assertEqual(review.importer.load()["entries"]["000001"]["status"], "committed")

    def test_old_version_change_blocks_import_before_publish_and_can_be_cleared(self):
        old = "Livery_0042_20261022142554"
        write_livery(self.save / old, {**self.files, "header": make_header("旧版")})
        review, _ = self.prepare(42)
        review.update({"action": "reopen_metadata"})
        item, = review.update({"action": "reopen_save"})["candidates"]
        mark = {"action": "approve", "candidate_id": item["id"], "old_directory": old,
                "old_sha256": item["comparisons"][0]["card"]["sha256"]}
        thumb = self.save / old / "bigThumb.webp"
        thumb.write_bytes(b"changed after browser displayed the comparison")
        with self.assertRaisesRegex(ValueError, "三件套摘要不符"):
            review.update(mark)
        thumb.write_bytes(self.files["bigThumb.webp"])
        review.update(mark)
        review.update({"action": "open_metadata"})
        report = review.update({"action": "open_import"})
        original_copy = review.importer.copy_livery

        def copy_then_change(source, target):
            original_copy(source, target)
            thumb.write_bytes(b"changed during import")

        with patch.object(review.importer, "copy_livery", side_effect=copy_then_change):
            blocked = self.commit(review, report)
        self.assertEqual(blocked["phase"], "save")
        self.assertIn("重新选择或清除标记", blocked["import_notice"]["text"])
        self.assertFalse((self.save / self.target(42)).exists())
        self.assertEqual(review.importer.load()["entries"][item["id"]]["status"], "failed")

        reopened = self.reopen(review)
        self.assertIn("old_version_error", reopened.update()["candidates"][0])
        reopened.update({"action": "reset", "candidate_id": item["id"]})
        reopened.update({"action": "approve", "candidate_id": item["id"]})
        reopened.update({"action": "open_metadata"})
        result = self.commit(reopened, reopened.update({"action": "open_import"}))
        self.assertEqual(result["import"]["entries"][0]["status"], "committed")
        self.assertIsNone(result["import"]["entries"][0]["old_directory"])
        self.assertEqual(thumb.read_bytes(), b"changed during import")

    def test_stale_plan_requires_confirmation_again(self):
        review, report = self.prepare(42, 43)
        review.update({"action": "reopen_metadata"})
        review.update({"action": "reopen_save"})
        review.update({"action": "skip", "candidate_id": report["pending_import"][0]["id"]})
        review.update({"action": "open_metadata"})
        review.update({"action": "open_import"})
        result = self.commit(review, report)
        self.assertIn("待导入清单已变化", result["import_notice"]["text"])
        self.assertEqual(list(self.save.iterdir()), [])
        self.assertFalse(review.importer.backup.exists())

    def test_post_review_collision_returns_to_save_without_importing_other_items(self):
        review, report = self.prepare(42, 43)
        occupied = self.save / self.target(42)
        occupied.mkdir()
        result = self.commit(review, report)
        self.assertEqual(result["phase"], "save")
        self.assertEqual(result["candidates"][0]["status"], "blocked_save")
        self.assertIn(self.target(42), result["import_notice"]["text"])
        self.assertEqual(list(self.save.iterdir()), [occupied])
        self.assertFalse(review.importer.backup.exists())

    def test_native_rename_protects_an_empty_directory_created_at_commit(self):
        review, report = self.prepare(42)

        def compete(source, target):
            if target == self.save / self.target(42):
                target.mkdir()
            rename_new(source, target)

        with patch("import_liveries.rename_new", side_effect=compete):
            result = self.commit(review, report)
        self.assertEqual(result["phase"], "save")
        self.assertEqual(list((self.save / self.target(42)).iterdir()), [])
        self.assertEqual(review.importer.load()["entries"]["000001"]["status"], "conflict")
        self.assertEqual(list(self.backups.glob(".fh6-import-*")), [])

    def test_failed_copy_and_interrupted_recording_resume_without_duplicate_writes(self):
        review, report = self.prepare(42, 43)

        def partial_copy(source, temporary):
            (temporary / "header").write_bytes(b"partial")
            raise OSError("interrupted copy")

        with patch.object(review.importer, "copy_livery", side_effect=partial_copy):
            failed = self.commit(review, report)
        self.assertEqual(failed["import"]["entries"][0]["status"], "failed")
        self.assertEqual(list(self.save.iterdir()), [])

        reopened = self.reopen(review)
        record = reopened.importer.record

        def interrupt_after_rename(journal, entry, status, **details):
            if status == "committed":
                raise KeyboardInterrupt
            record(journal, entry, status, **details)

        with patch.object(reopened.importer, "record", side_effect=interrupt_after_rename):
            with self.assertRaises(KeyboardInterrupt):
                self.commit(reopened, reopened.update())
        first = self.save / self.target(42)
        old_identity = first.stat().st_ino
        self.assertTrue(first.is_dir())
        self.assertFalse((self.save / self.target(43)).exists())

        reopened = self.reopen(review)
        recovered = reopened.update()
        self.assertEqual(recovered["import"]["entries"][0]["status"], "committed")
        self.assertEqual([item["target_name"] for item in recovered["pending_import"]], [self.target(43)])
        final = self.commit(reopened, recovered)
        self.assertEqual([item["status"] for item in final["import"]["entries"]], ["committed", "committed"])
        self.assertEqual(first.stat().st_ino, old_identity)
        self.assertEqual(list(self.backups.glob(".fh6-import-*")), [])

    def test_removed_current_link_stops_a_reopened_batch(self):
        review, report = self.prepare(42)
        if os.name == "nt":
            self.remove_current()
        else:
            self.current.unlink()
        reopened = self.reopen(review)
        blocked = self.commit(reopened, report)
        self.assertIn("当前存档版本已切换", blocked["import_notice"]["text"])
        self.assertEqual(list(self.save.iterdir()), [])

    def test_reading_follows_current_when_the_reviewed_version_disappears(self):
        review, plan = self.prepare(42)
        initial = self.commit(review, plan)
        self.assertEqual(initial["game_locations"]["imported"][0]["position"], {"row": 1, "column": 1})
        self.assertNotIn("game_date", initial["game_locations"]["imported"][0])
        target = self.target(42)
        new_save = self.account / "725" / "ContainersRoot"
        new_save.mkdir(parents=True)
        shutil.copytree(self.save / target, new_save / target)
        (new_save / self.target(41)).mkdir()
        if os.name == "nt":
            self.remove_current()
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.current), str(new_save.parent)],
                           check=True, capture_output=True)
        else:
            self.current.unlink()
            self.current.symlink_to(new_save.parent, target_is_directory=True)
        self.save.parent.rename(self.root / "old-save-version")

        for opened in (review, self.reopen(review)):
            result = opened.update()
            imported = result["game_locations"]["imported"][0]
            self.assertEqual(Path(result["save_path"]), self.current / "ContainersRoot")
            self.assertEqual(imported["position"], {"row": 2, "column": 1})
            self.assertEqual(opened.thumbnail("save", target), self.files["bigThumb.webp"])
            self.assertIn("当前存档版本已切换", result["import"]["blocked"])

        (new_save / target / "header").write_bytes(make_header(
            "新版本中的同名目录", date_words=(2026, 9, 0, 24, 16, 30, 49, 254),
        ))
        changed = review.update()["game_locations"]
        imported = changed["imported"][0]
        self.assertEqual(changed["order_revision"], result["game_locations"]["order_revision"])
        self.assertEqual(imported["position"], {"row": 2, "column": 1})
        self.assertEqual(imported["game_date"], "2026-09-24")
        self.assertEqual(imported["file_changes"], [{"path": "header", "change": "modified"}])
        self.assertNotIn("error", imported)
        (new_save / target / "C_livery").write_bytes(b"unverified body")
        replaced = review.locations_from_history()["imported"][0]
        self.assertEqual(replaced["position"], {"row": 2, "column": 1})
        self.assertIn("无法核实", replaced["error"])
        with self.assertRaisesRegex(ValueError, "无法核实"):
            review.locate_in_game({"method": "wheel", "candidate_id": imported["candidate_id"], "target_name": target})

        new_batch, report = self.prepare(43, full=True)
        backup = json.loads(Path(report["backup_manifest"]).read_bytes())
        self.assertEqual(backup["entries"]["current"]["relative_target"], "725")
        self.assertEqual(new_batch.importer.save_root, new_save)

    def test_backup_comparison_uses_each_current_and_reports_one_change_per_folder(self):
        paint = self.target(99)
        write_livery(self.save / paint, self.files)
        (self.save / "UserProfile").mkdir()
        (self.save / "OldFolder").mkdir()
        review, _ = self.prepare(42, full=True)

        new_save = self.account / "738" / "ContainersRoot"
        shutil.copytree(self.save, new_save)
        if os.name == "nt":
            self.remove_current()
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.current), str(new_save.parent)],
                           check=True, capture_output=True)
        else:
            self.current.unlink()
            self.current.symlink_to(new_save.parent, target_is_directory=True)
        (self.save / "InactiveOnly").mkdir()
        self.settings.write_bytes(b"changed metadata")
        (new_save / "root-file").write_bytes(b"ignored")
        (new_save / "UserProfile").rmdir()
        (new_save / "userSettings").mkdir()
        preview = self.restore_preview(review, "compare")
        self.assertEqual(Path(preview["target"]), self.current / "ContainersRoot")
        self.assertEqual(preview["changes"], [])

        (new_save / "OldFolder").rmdir()
        (new_save / "NewFolder" / "nested").mkdir(parents=True)
        (new_save / paint / "C_livery").write_bytes(b"PAINT")
        (new_save / paint / "bigThumb.webp").unlink()
        self.assertEqual(self.restore_preview(review, "compare")["changes"], [
            {"path": paint, "change": "modified"},
            {"path": "NewFolder", "change": "added"},
            {"path": "OldFolder", "change": "removed"},
        ])

    def test_compare_while_game_runs_or_syncs_preserves_save(self):
        review, plan = self.prepare(42, full=True)
        self.commit(review, plan)
        before = snapshot(self.account, allow_links=True)
        expected = [{"path": self.target(42), "change": "added"}]
        with patch("import_liveries.game_running", return_value=True):
            self.assertEqual(review.compare_saved_backup()["changes"], expected)
            self.assertIn("关闭 FH6", review.update()["import"]["blocked"])
        self.sync.mkdir()
        self.assertEqual(review.compare_saved_backup()["changes"], expected)
        denied = review.update({"action": "preview_restore", "restore_kind": "full"})
        self.assertIn("正在同步", denied["import_notice"]["text"])
        self.assertEqual(snapshot(self.account, allow_links=True), before)

    def test_restore_uses_selected_batch_snapshot_and_keeps_an_archive(self):
        existing = self.save / self.target(99)
        write_livery(existing, self.files)
        initial, _ = snapshot(self.account, allow_links=True)
        first, report = self.prepare(42, full=True)
        self.commit(first, report)
        self.settings.write_bytes(b"changed after first import")
        (self.account / "game-progress").write_bytes(b"new progress")
        for index in range(42):
            (self.account / f"progress-{index}").touch()
        second, report = self.prepare(43, full=True)
        self.commit(second, report)
        preview = self.restore_preview(second, "full")
        self.assertEqual(preview["backup_manifest"], report["backup_manifest"])
        self.assertFalse(self.restore(second, preview)["import_notice"]["error"])
        self.assertTrue((self.save / self.target(42)).is_dir())
        self.assertFalse((self.save / self.target(43)).exists())
        self.assertEqual(self.reopen(first).update()["import"]["entries"][0]["status"], "committed")
        self.assertEqual(self.restore_preview(first, "remove", "000001")["change_count"], 0)

        preview = self.restore_preview(first, "full")
        self.assertIn({"change": "modified", "path": "724.json"}, preview["changes"])
        self.assertIn({"change": "removed", "path": "game-progress"}, preview["changes"])
        self.assertGreater(len(preview["changes"]), 40)
        self.assertEqual(len(preview["changes"]), preview["change_count"])
        result = self.restore(first, preview)
        self.assertEqual(result["import_notice"]["file_changes"], {"target": str(self.account), "changes": preview["changes"]})
        self.assertEqual(result["import_notice"]["error"], False, result["import_notice"])
        self.assertEqual(snapshot(self.account, allow_links=True)[0], initial)
        self.assertEqual(self.current.resolve(), self.save.parent)
        archive = Path(result["import"]["restore"]["last"]["archive"])
        self.assertEqual((archive / "game-progress").read_bytes(), b"new progress")
        self.assertEqual((archive / "724.json").read_bytes(), b"changed after first import")
        for review in (first, second):
            report = self.reopen(review).update()
            self.assertEqual(report["import"]["entries"][0]["status"], "reverted")
            self.assertEqual(report["pending_import"], [])

        self.assertFalse(self.restore(second, self.restore_preview(second, "full"))["import_notice"]["error"])
        self.assertTrue((self.save / self.target(42)).is_dir())
        self.assertEqual(self.reopen(first).update()["import"]["entries"][0]["status"], "committed")

    def test_single_undo_previews_changes_rejects_stale_confirmation_and_keeps_other_livery(self):
        review, report = self.prepare(42, 43)
        self.commit(review, report)
        first = self.save / self.target(42)
        second = self.save / self.target(43)
        original_preview = self.restore_preview(review, "remove", "000001")
        changed = first / "header"
        changed.write_bytes(b"game edited this header")
        stale = self.restore(review, original_preview)
        self.assertIn("重新预览", stale["import_notice"]["text"])
        self.assertTrue(first.is_dir())
        preview = self.restore_preview(review, "remove", "000001")
        self.assertEqual(preview["changes"], [{"path": "header", "change": "modified"}])
        self.sync.mkdir()
        marker = self.sync / "marker"
        marker.touch()
        self.assertIn("正在同步", self.restore(review, preview)["import_notice"]["text"])
        self.assertTrue(first.is_dir())
        marker.unlink()
        self.sync.rmdir()
        result = self.restore(review, preview)
        self.assertFalse(result["import_notice"]["error"], result["import_notice"])
        self.assertFalse(first.exists())
        self.assertEqual((second / "header").read_bytes(), self.files["header"])
        archived = Path(result["import"]["restore"]["last"]["archive"])
        self.assertEqual(archived.name, self.target(42))
        self.assertEqual((archived / "header").read_bytes(), b"game edited this header")
        self.assertEqual([item["status"] for item in result["import"]["entries"]], ["reverted", "committed"])
        self.assertEqual(result["pending_import"], [])
        self.assertEqual([item["target_name"] for item in result["game_locations"]["imported"]], [self.target(43)])
        self.assertEqual(result["game_locations"]["imported"][0]["position"], {"row": 1, "column": 1})

    def test_author_undo_preserves_later_artwork_and_metadata_changes(self):
        header_id, body_id, edited_id = b"headerID", b"bodyID01", b"editedID"
        self.files["header"] = make_header("星空", "", identity=header_id)
        self.files["C_livery"] = make_livery([], identity=body_id)
        write_livery(self.save / self.target(99), {**self.files,
                     "header": make_header("已有涂装", "选中的作者", identity=edited_id, carid=99)})
        review, _ = self.prepare(42)
        metadata = review.update({"action": "reopen_metadata"})
        queued, = metadata["pending_import"]
        review.update({"action": "edit_author", "candidate_id": queued["id"], "confirmed": True,
                       "header_sha256": queued["sha256"]["header"], "body_sha256": queued["sha256"]["C_livery"],
                       "author_name": "选中的作者", "author_identity": edited_id.hex().upper()})
        self.commit(review, review.update({"action": "open_import"}))
        target = self.save / self.target(42)
        later_header = make_header("后来改名", "选中的作者", identity=edited_id)
        later_body = make_livery([vinyl_group([vinyl_record(9)])], identity=edited_id)
        (target / "header").write_bytes(later_header)
        (target / "C_livery").write_bytes(later_body)
        (target / "bigThumb.webp").write_bytes(b"later thumb")
        (target / "note").write_bytes(b"later file")
        preview = self.restore_preview(review, "author", queued["id"])
        self.assertEqual(preview["before"]["name"], "选中的作者")
        self.assertEqual(preview["after"]["name"], "")
        restored = self.restore(review, preview)
        self.assertFalse(restored["import_notice"]["error"], restored["import_notice"])
        archived = Path(restored["import"]["restore"]["last"]["archive"])
        self.assertEqual(restored["import_notice"]["file_changes"], {
            "target": str(target), "changes": [{"path": name, "change": "modified"} for name in ("C_livery", "header")],
        })
        self.assertEqual(archived.name, target.name)
        self.assertEqual((archived / "header").read_bytes(), later_header)
        header = checked_header((target / "header").read_bytes())
        self.assertEqual((header.name, header.author, header.author_identity), ("后来改名", "", header_id.hex().upper()))
        verify_livery_author(later_body, (target / "C_livery").read_bytes(), 42, body_id.hex().upper())
        self.assertEqual((target / "bigThumb.webp").read_bytes(), b"later thumb")
        self.assertEqual((target / "note").read_bytes(), b"later file")
        self.assertTrue(self.reopen(review).update()["import"]["entries"][0]["author_restored"])
        undo = self.restore_preview(review, "remove", queued["id"])
        self.assertEqual(undo["changes"], [{"path": "note", "change": "added"}])

    def test_interrupted_single_undo_resumes_with_the_recorded_archive_layout(self):
        for car, legacy in ((42, False), (43, True)):
            with self.subTest(legacy=legacy):
                review, report = self.prepare(car)
                self.commit(review, report)
                preview = self.restore_preview(review, "remove", "000001")
                restorer = review.restorer
                archive_path = restorer.archive_path

                def choose_archive(record, work, target):
                    return work / "original" if legacy else archive_path(record, work, target)

                def interrupt_history(path, payload, **kwargs):
                    if path == restorer.history:
                        raise KeyboardInterrupt
                    write_report(path, payload, **kwargs)

                with patch.object(restorer, "archive_path", side_effect=choose_archive), \
                        patch("restore_liveries.write_report", side_effect=interrupt_history):
                    with self.assertRaises(KeyboardInterrupt):
                        self.restore(review, preview)
                if legacy:
                    pending = json.loads(restorer.pending.read_bytes())
                    pending.pop("archive_name")
                    write_report(restorer.pending, pending)
                result = self.reopen(review).update({"action": "resume_restore", "confirmed": True})
                self.assertFalse(result["import_notice"]["error"], result["import_notice"])
                self.assertEqual(result["import_notice"]["file_changes"]["changes"],
                                 [{"path": name, "change": "removed"} for name in sorted(self.files)])
                archive = Path(result["import"]["restore"]["last"]["archive"])
                self.assertEqual(archive.name, "original" if legacy else self.target(car))
                self.assertEqual((archive / "header").read_bytes(), self.files["header"])

    def test_interrupted_full_restore_can_resume_or_cancel_after_reopening(self):
        review, report = self.prepare(42)
        self.commit(review, report)
        preview = self.restore_preview(review, "full")

        def interrupt(source, target):
            if source.name == "replacement":
                raise KeyboardInterrupt
            rename_new(source, target)

        with patch("restore_liveries.rename_new", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.restore(review, preview)
        self.assertFalse(self.account.exists())
        reopened = self.reopen(review)
        state = reopened.update()
        self.assertTrue(state["import"]["restore"]["pending"])
        self.assertIn("恢复未完成", state["game_locations"]["error"])
        cancel = reopened.update({"action": "cancel_restore", "confirmed": True})
        self.assertFalse(cancel["import_notice"]["error"], cancel["import_notice"])
        self.assertTrue((self.save / self.target(42)).is_dir())

        preview = self.restore_preview(reopened, "full")
        with patch("restore_liveries.rename_new", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.restore(reopened, preview)
        self.sync.mkdir()
        marker = self.sync / "marker"
        marker.touch()
        reopened = self.reopen(review)
        blocked = reopened.update({"action": "resume_restore", "confirmed": True})
        self.assertIn("正在同步", blocked["import_notice"]["text"])
        self.assertFalse(self.account.exists())
        marker.unlink()
        self.sync.rmdir()
        resumed = reopened.update({"action": "resume_restore", "confirmed": True})
        self.assertFalse(resumed["import_notice"]["error"], resumed["import_notice"])
        self.assertTrue(self.current.is_dir())
        self.assertFalse((self.save / self.target(42)).exists())


if __name__ == "__main__":
    unittest.main()
