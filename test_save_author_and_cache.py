import json
import os
import subprocess
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from cache_cleanup import CacheCleanup
from dedupe_liveries import write_report
from import_liveries import SaveAccount, rename_new, snapshot
from livery_cache_lock import CacheBusy, cache_guard
from livery_generation import color_steps
from livery_metadata import checked_header
from livery_paths import ImportBlocked, describe_save
from livery_settings import Settings
from livery_vinyls import read_livery_payload
from save_author_tools import SaveAuthorTool
from test_dedupe_liveries import write_livery
from test_review_liveries import make_header, make_livery, vinyl_group, vinyl_record
from unpack_liveries import scan_batch
from wheel_navigator_service import NavigatorPage


FIRST = "Livery_0042_20261124120000"
SECOND = "Livery_0042_20261124120001"
THIRD = "Livery_0042_20261124120002"
ORIGINAL_BODY = bytes.fromhex("33445566778899AA")
PLAYER_B = {"name": "绘师", "identity": "1111111111111111"}
PLAYER_C = {"name": "绘师", "identity": "2222222222222222"}


def junction(path, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(target)], check=True, capture_output=True)
    else:
        path.symlink_to(target, target_is_directory=True)


def remove_link(path):
    if path.is_junction():
        path.rmdir()
    elif path.is_symlink():
        path.unlink()


class SaveToolsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("livery_metadata.online_car_names", return_value={}))
        self.enterContext(patch("import_liveries.game_running", return_value=False))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        environment = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local")})
        environment.start()
        self.addCleanup(environment.stop)
        self.save = self.root / "copy" / "ContainersRoot"
        self.save.mkdir(parents=True)
        self.download = self.root / "download"
        self.download.mkdir()
        self.backup = self.root / "custom-backup"
        self.staging = self.root / "custom-staging"
        self.settings = Settings(save_path=self.save, save_is_copy=True, download_root=self.download,
                                 backup_root=self.backup, staging_root=self.staging)
        self.populate(self.save)

    @staticmethod
    def populate(save):
        write_livery(save / FIRST, {"header": make_header("同名涂装", "", identity=bytes(8)),
                                    "C_livery": make_livery([], identity=ORIGINAL_BODY), "bigThumb.webp": b"test"})
        for directory, author in ((SECOND, PLAYER_B), (THIRD, PLAYER_C)):
            identity = bytes.fromhex(author["identity"])
            write_livery(save / directory, {"header": make_header("同名涂装", author["name"], identity=identity),
                                            "C_livery": make_livery([], identity=identity), "bigThumb.webp": b"other"})

    def author(self, path=None):
        return SaveAuthorTool(describe_save(path or self.save, copy=path is None), self.backup)

    def cleanup(self):
        return CacheCleanup(self.settings, (self.save,))

    def test_navigator_inspection_is_read_only_scoped_and_revision_bound(self):
        store = Mock()
        store.load.return_value.settings = self.settings
        page = NavigatorPage(store, describe_save(self.save, copy=True), author_tools=True)
        flat = "Livery_0042_20261124120500"
        for part in ("header", "C_livery"):
            (self.save / f"{flat}.{part}").write_bytes((self.save / FIRST / part).read_bytes())
        with patch("import_liveries.game_running", return_value=True), patch.object(
                SaveAuthorTool, "recover", side_effect=AssertionError("read must not recover")):
            view = page.request({"action": "load"})
            self.assertFalse(view["status"]["writable"])
            data = {"action": "inspect", "page": view["page"], "revision": view["revision"]}
            rows = page.request({**data, "keys": [FIRST, flat, SECOND]})["results"]
            self.assertTrue(rows[FIRST]["body_sha256"])
            self.assertEqual(rows[FIRST]["body_sha256"], rows[flat]["body_sha256"])
            self.assertNotEqual(rows[FIRST]["body_sha256"], rows[SECOND]["body_sha256"])
            self.assertIn("status", rows[FIRST]["generation"])
            detail = page.request({**data, "keys": [FIRST], "detail": True})["results"][FIRST]
            self.assertEqual(self.author().target(detail["id"])[0], self.save / FIRST)
            self.assertNotIn("id", page.request({**data, "keys": [flat], "detail": True})["results"][flat])
            self.assertFalse(self.backup.exists())
            for keys in ([], ["../outside"], [FIRST] * 17):
                with self.assertRaises(ValueError):
                    page.request({**data, "keys": keys})
            (self.save / FIRST / "C_livery").write_bytes(b"updated")
            with self.assertRaisesRegex(ValueError, "存档已变化"):
                page.request({**data, "keys": [FIRST]})

    @staticmethod
    def key(tool, name=FIRST):
        return next(row["id"] for row in tool.list()["rows"] if row["directory"] == name)

    @staticmethod
    def open_session(tool, progress=lambda *args, **kwargs: None):
        return tool.open("author-" + uuid.uuid4().hex, progress)

    @staticmethod
    def commit(tool, plan, author=None, progress=lambda *args, **kwargs: None, *, session=None):
        return tool.start(plan["id"], plan["token"], plan["key"], plan["action"], author, progress, session=session)

    def test_read_only_list_and_partial_metadata(self):
        bad = self.save / "Livery_0042_20261124120100"
        write_livery(bad, {"header": make_header("损坏涂装"), "C_livery": b"invalid"})
        blank = self.save / "Livery_0042_20261124120200"
        write_livery(blank, {"header": make_header("空白作者", "　 "), "C_livery": make_livery([])})
        no_header = self.save / "Livery_0042_20261124120300"
        write_livery(no_header, {"C_livery": make_livery([])})
        before, _ = snapshot(self.save)
        tool = self.author()
        rows = {row["directory"]: row for row in tool.list()["rows"]}
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[FIRST]["author"], "")
        self.assertEqual(rows[FIRST]["author_issues"], [
            "作者显示名为空", "header 与 C_livery 的作者身份字段不一致",
        ])
        self.assertEqual(rows[SECOND]["author"], PLAYER_B["name"])
        self.assertEqual(rows[SECOND]["author_issues"], [])
        self.assertEqual(rows[blank.name]["author"], "")
        self.assertEqual(rows[blank.name]["author_issues"], ["作者显示名为空"])
        self.assertEqual(rows[bad.name]["author"], "绘师甲")
        self.assertTrue(rows[bad.name]["author_issues"][0].startswith("C_livery 读取异常"))
        self.assertIsNone(rows[no_header.name]["author"])
        self.assertTrue(rows[no_header.name]["author_issues"][0].startswith("header 读取异常"))
        item = tool.detail(self.key(tool))
        self.assertEqual((item["author"], item["identity"], item["body_identity"]), ("", "0" * 16, ORIGINAL_BODY.hex().upper()))
        self.assertEqual(tool.authors()["authors"], [
            {**PLAYER_B, "source_count": 1}, {**PLAYER_C, "source_count": 1},
            {"name": "绘师甲", "identity": "0" * 16, "source_count": 1},
        ])
        bad_item = tool.detail(self.key(tool, bad.name))
        self.assertEqual(bad_item["name"], "损坏涂装")
        self.assertFalse(bad_item["editable"])
        self.assertEqual(set(bad_item["errors"]), {"C_livery", "thumbnail"})
        with self.assertRaisesRegex(ValueError, "bigThumb.webp"):
            tool.thumbnail(self.key(tool))
        with self.assertRaisesRegex(ImportBlocked, "重新进入工具"):
            tool.preview(self.key(tool), "change", PLAYER_B)
        self.assertFalse(self.backup.exists())
        self.assertEqual(snapshot(self.save)[0], before)

    def test_one_backup_per_visit_idempotent_edits_and_undo_after_cache_removal(self):
        extra = self.save / FIRST / "extra"
        extra.mkdir()
        (extra / "metadata").write_bytes(b"untouched")
        untouched = snapshot(self.save / SECOND)[0]
        tool = self.author()
        before, _ = snapshot(self.save)
        session = self.open_session(tool)
        manifest = Path(session["backup_manifest"])
        self.assertEqual(json.loads(manifest.read_bytes())["entries"], before)
        self.assertEqual(snapshot(manifest.parent / "files")[0], before)
        self.assertEqual(tool.open(session["id"], lambda *args, **kwargs: None), session)
        self.assertTrue(tool.preview(self.key(tool, SECOND), "change", PLAYER_B, session=session)["no_change"])
        for author in (PLAYER_B, PLAYER_C):
            plan = tool.preview(self.key(tool), "change", author, session=session)
            phases = []
            event = self.commit(tool, plan, author, lambda phase, **kw: phases.append(phase), session=session)
            self.assertEqual(event["phase"], "done")
            row = next(row for row in tool.list()["rows"] if row["directory"] == FIRST)
            self.assertEqual(row["author"], author["name"])
            self.assertEqual(row["author_issues"], [])
            self.assertEqual(phases, ["verify", "write"])
            self.assertEqual(self.commit(tool, plan, author, session=session), event)
            self.assertEqual(plan["backup_manifest"], str(manifest))
            self.assertEqual(json.loads(manifest.read_bytes())["entries"], before)
        self.assertEqual(snapshot(self.save / SECOND)[0], untouched)
        cache = self.cleanup()
        self.assertEqual(len(cache.list()["backup"]["items"]), 1)
        new_session = self.open_session(self.author())
        self.assertNotEqual(new_session["backup_manifest"], session["backup_manifest"])
        self.assertEqual(json.loads(Path(new_session["backup_manifest"]).read_bytes())["entries"], snapshot(self.save)[0])
        ids = [row["id"] for row in cache.list()["backup"]["items"]]
        deletion = cache.preview("backup", ids)
        self.assertEqual(cache.delete("backup", ids, deletion["token"])["deleted"], 2)
        with self.assertRaisesRegex(ImportBlocked, "全量备份无法读取"):
            tool.preview(self.key(tool), "change", PLAYER_B, session=session)
        changed = make_livery([vinyl_group([vinyl_record(17)])], identity=bytes.fromhex(PLAYER_C["identity"]))
        target = self.save / FIRST
        (target / "header").write_bytes(make_header("改名后的涂装", PLAYER_C["name"], identity=bytes.fromhex(PLAYER_C["identity"])))
        (target / "C_livery").write_bytes(changed)
        (target / "bigThumb.webp").write_bytes(b"replaced")
        for expected in (PLAYER_B, {"name": "", "identity": "0" * 16}):
            restarted = self.author()
            preview = restarted.preview(self.key(restarted), "undo", None)
            self.commit(restarted, preview)
            self.assertEqual(checked_header((target / "header").read_bytes()).identity(), expected)
        self.assertEqual(checked_header((target / "header").read_bytes()).name, "改名后的涂装")
        final_body = read_livery_payload((target / "C_livery").read_bytes(), 42)
        self.assertEqual(final_body.author_identity, ORIGINAL_BODY.hex().upper())
        self.assertEqual(final_body.data[0x2A:], read_livery_payload(changed, 42).data[0x2A:])
        row = next(row for row in self.author().list()["rows"] if row["directory"] == FIRST)
        self.assertEqual(len(row["author_issues"]), 2)
        self.assertEqual((target / "bigThumb.webp").read_bytes(), b"replaced")
        self.assertEqual((extra / "metadata").read_bytes(), b"untouched")
        self.assertFalse(self.cleanup().list()["backup"]["items"])

    def test_list_skips_tree_and_detail_cache_is_content_bound(self):
        path = self.save / FIRST / "C_livery"
        path.write_bytes(make_livery([vinyl_group([vinyl_record(0x8123)])]))
        tool = self.author()
        with patch("livery_vinyls.ArtworkReader.read", side_effect=AssertionError("unexpected tree walk")):
            key = self.key(tool)
        self.assertEqual(tool.detail(key)["body"]["logos"], 1)
        with patch("livery_vinyls.ArtworkReader.read", side_effect=AssertionError("cache miss")):
            self.assertEqual(self.author().detail(key)["body"]["logos"], 1)
        path.write_bytes(make_livery([vinyl_group([vinyl_record(101)])]))
        self.assertEqual(tool.detail(key)["body"]["logos"], 0)

    def test_generation_scan_is_read_only_bounded_and_content_bound(self):
        tool = self.author()
        path = self.save / FIRST / "C_livery"
        shapes = [vinyl_record(101, bgra=i.to_bytes(4, "little")) for i in range(300)]
        path.write_bytes(make_livery([vinyl_group(shapes)], state=17))
        other = self.save / SECOND / "C_livery"
        other.write_bytes(path.read_bytes())
        bad = self.save / THIRD / "C_livery"
        bad.write_bytes(make_livery([], artwork_tag=b"oops"))
        before = snapshot(self.save)
        rows = tool.list()["rows"]
        self.assertIsNone(rows[0]["generation"])
        with patch("livery_generation.color_steps", wraps=color_steps) as detector:
            results = tool.generation_batch(rows)["results"]
            self.assertEqual(detector.call_count, 1)
            self.assertEqual(results[rows[0]["id"]]["total"], 300)
            self.assertEqual(results[rows[2]["id"]]["status"], "unknown")
            self.assertEqual(tool.detail(rows[0]["id"])["generation"], results[rows[0]["id"]])
            self.assertEqual(detector.call_count, 1)
        self.assertEqual(snapshot(self.save), before)
        self.assertFalse(self.backup.exists())
        with patch("livery_generation.ALGORITHM_VERSION", 99):
            self.assertIsNone(tool.list()["rows"][0]["generation"])
            self.assertEqual(tool.generation_batch(rows)["results"][rows[0]["id"]]["version"], 99)
        path.write_bytes(make_livery([]))
        changed = tool.generation_batch(rows)["results"][rows[0]["id"]]
        self.assertEqual(changed["status"], "unknown")
        self.assertIn("变化", changed["error"])
        self.assertEqual(tool.detail(rows[0]["id"])["generation"]["reason"], "no_layers")
        for targets in ([], rows * 9, [{}], "invalid"):
            with self.assertRaises(ValueError):
                tool.generation_batch(targets)

    def test_explicit_edit_scopes_and_undo_on_conflicting_pair(self):
        tool = self.author()
        session = self.open_session(tool)
        target = self.save / FIRST
        initial = snapshot(target)[0]
        original_body = (target / "C_livery").read_bytes()
        rename = {"scope": "name", "name": "测试🚗"}
        sync = {"scope": "identity", **PLAYER_B}
        for invalid in ({"scope": "name", "name": " "}, {"scope": "name", **PLAYER_C},
                        {"scope": "identity", "identity": PLAYER_B["identity"]}, {"scope": "unknown", **PLAYER_C}):
            with self.assertRaises(ImportBlocked):
                tool.preview(self.key(tool), "change", invalid, session=session)
        plan = tool.preview(self.key(tool), "change", rename, session=session)
        self.assertEqual(plan["after"], {**plan["before"], "name": rename["name"]})
        self.commit(tool, plan, rename, session=session)
        self.assertEqual((target / "C_livery").read_bytes(), original_body)
        detail = tool.detail(self.key(tool))
        self.assertFalse(detail["diagnostics"]["same"])
        self.assertEqual(detail["body"]["tree_layers"], 0)
        self.assertEqual(detail["pair_bytes"], sum((target / f).stat().st_size for f in ("C_livery", "header")))
        plan = tool.preview(self.key(tool), "change", sync, session=session)
        self.assertEqual(plan["after"]["name"], rename["name"])
        self.commit(tool, plan, sync, session=session)
        updated = tool.detail(self.key(tool))
        self.assertEqual(updated["identity"], PLAYER_B["identity"])
        self.assertEqual(updated["body_identity"], PLAYER_B["identity"])
        for _ in range(2):
            self.commit(tool, tool.preview(self.key(tool), "undo", None))
        self.assertEqual(snapshot(target)[0], initial)

    def test_manual_pair_and_empty_name_round_trip(self):
        tool = self.author()
        session = self.open_session(tool)
        key = self.key(tool)
        original = snapshot(self.save / FIRST)[0]
        for selection in ({"scope": "both", "name": "手填", "manual_identity": "ab"*8},
                          {"scope": "name", "name": ""},
                          {"scope": "identity", "manual_identity": "cd"*8}):
            plan = tool.preview(key, "change", selection, session=session)
            self.commit(tool, plan, selection, session=session)
            key = self.key(tool)
            current = tool.detail(key)
            self.assertEqual(current["author"], selection.get("name", ""))
            expected = selection.get("manual_identity", "ab"*8).upper()
            self.assertEqual((current["identity"], current["body_identity"]), (expected, expected))
        for _ in range(3):
            self.commit(tool, tool.preview(self.key(tool), "undo", None))
        self.assertEqual(snapshot(self.save / FIRST)[0], original)

    def test_name_write_failure_aborts_without_changing_original(self):
        tool = self.author()
        session = self.open_session(tool)
        request = {"scope": "name", "name": "新名称"}
        plan = tool.preview(self.key(tool), "change", request, session=session)
        initial = snapshot(self.save / FIRST)[0]
        with patch("save_author_tools.replace_bytes", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.commit(tool, plan, request, session=session)
        self.assertEqual(snapshot(self.save / FIRST)[0], initial)
        self.assertIsNone(tool.list()["recovery"])
        self.assertFalse(tool.detail(self.key(tool))["undoable"])

    @unittest.skipUnless(os.name == "nt", "Windows directory sharing semantics")
    def test_backup_retries_while_manifest_is_open(self):
        account = SaveAccount(self.save, self.backup, describe_save(self.save, copy=True), "batch-retry")
        attempts = []

        def publish(source, target):
            attempts.append(source)
            if len(attempts) == 1:
                with (source / "manifest.json").open("rb"):
                    rename_new(source, target)
            else:
                rename_new(source, target)

        with patch("import_liveries.rename_new", side_effect=publish), patch("import_liveries.sleep") as wait:
            manifest = account.backup_before_scan()
        wait.assert_called_once()
        self.assertEqual(attempts, [attempts[0]] * 2)
        self.assertEqual(manifest, account.backup / "manifest.json")
        self.assertEqual(account.verify_backup(account.backup)["entries"], snapshot(account.account)[0])

    def test_backup_retry_is_bounded_and_never_overwrites(self):
        account = SaveAccount(self.save, self.backup, describe_save(self.save, copy=True), "batch-busy")
        busy = PermissionError("access denied")
        busy.winerror = 5
        with patch("import_liveries.rename_new", side_effect=busy) as publish, patch("import_liveries.sleep") as wait:
            with self.assertRaisesRegex(ImportBlocked, "无法在备份目录内完成重命名"):
                account.backup_before_scan()
        self.assertEqual(publish.call_count, 7)
        self.assertEqual(wait.call_count, 6)
        self.assertEqual(list(account.backup.parent.iterdir()), [])
        account.backup.mkdir()
        with patch("import_liveries.sleep") as wait:
            with self.assertRaises(FileExistsError):
                account.backup_before_scan()
        wait.assert_not_called()
        self.assertEqual(list(account.backup.iterdir()), [])

    def test_backup_failure_preview_expiry_and_interruption(self):
        tool = self.author()
        before, _ = snapshot(self.save / FIRST)
        with patch("import_liveries.shutil.copyfile", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.open_session(tool)
        self.assertEqual(snapshot(self.save / FIRST)[0], before)
        self.assertFalse(self.cleanup().list()["backup"]["items"])
        with patch("import_liveries.rename_new", side_effect=PermissionError("access denied")):
            with self.assertRaisesRegex(ImportBlocked, "无法在备份目录内完成重命名"):
                self.open_session(tool)
        self.assertFalse(self.cleanup().list()["backup"]["items"])

        def sibling_rename(source, target):
            self.assertEqual(source.parent, target.parent)
            rename_new(source, target)

        with patch("import_liveries.rename_new", side_effect=sibling_rename) as rename:
            session = self.open_session(tool)
        rename.assert_called_once()
        stale = tool.preview(self.key(tool), "change", PLAYER_B, session=session)
        (self.save / FIRST / "bigThumb.webp").write_bytes(b"new")
        with self.assertRaisesRegex(ImportBlocked, "重新预览"):
            self.commit(tool, stale, PLAYER_B, session=session)

        interrupted = tool.preview(self.key(tool), "change", PLAYER_B, session=session)

        def interrupt(source, target):
            if source.name == "replacement":
                raise OSError("simulated interruption")
            rename_new(source, target)

        with patch("save_author_tools.rename_new", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "interruption"):
                self.commit(tool, interrupted, PLAYER_B, session=session)
        self.assertFalse((self.save / FIRST).exists())
        pending = self.cleanup().list()["backup"]["items"]
        self.assertEqual(pending[0]["status"], "busy")
        restarted = self.author()
        self.assertEqual(self.open_session(restarted)["recovery"]["phase"], "done")
        self.assertEqual(restarted.detail(self.key(restarted))["identity"], PLAYER_B["identity"])
        self.assertEqual((self.save / FIRST / "bigThumb.webp").read_bytes(), b"new")
        self.assertIsNone(restarted.list()["recovery"])

    def test_undo_rejects_externally_rewritten_author_and_replaced_directory(self):
        tool = self.author()
        session = self.open_session(tool)
        plan = tool.preview(self.key(tool), "change", PLAYER_B, session=session)
        self.commit(tool, plan, PLAYER_B, session=session)
        target = self.save / FIRST
        (target / "header").write_bytes(make_header("changed", PLAYER_C["name"], identity=bytes.fromhex(PLAYER_C["identity"])))
        with self.assertRaisesRegex(ImportBlocked, "外部改写"):
            tool.preview(self.key(tool), "undo", None)
        target.rename(self.root / "moved")
        write_livery(target, {"header": make_header("same asset ID", PLAYER_B["name"], identity=bytes.fromhex(PLAYER_B["identity"])),
                              "C_livery": make_livery([], identity=bytes.fromhex(PLAYER_B["identity"]))})
        with self.assertRaisesRegex(ImportBlocked, "目录"):
            tool.preview(self.key(tool), "undo", None)

    def test_account_backup_scope_and_sync_or_version_switch_blocks_author_write(self):
        pgs = self.root / "pgs"
        account = pgs / "u_01"
        version = account / "1" / "ContainersRoot"
        version.mkdir(parents=True)
        self.populate(version)
        current = account / "current"
        junction(current, version.parent)
        self.addCleanup(remove_link, current)
        (account / "other-account-data").write_bytes(b"settings")
        logical = current / "ContainersRoot"
        tool = self.author(logical)
        sync = pgs / "t_01_sync"
        signal = sync / "transfer"
        before, _ = snapshot(version / FIRST)

        def start_sync(phase, **details):
            if phase == "backup" and details.get("count") == 0:
                sync.mkdir()
                signal.touch()

        with self.assertRaisesRegex(ImportBlocked, "正在同步"):
            self.open_session(tool, start_sync)
        self.assertEqual(snapshot(version / FIRST)[0], before)
        signal.unlink()
        sync.rmdir()
        next_version = account / "2" / "ContainersRoot"
        next_version.mkdir(parents=True)
        self.populate(next_version)

        def switch(phase, **details):
            if phase == "backup" and details.get("count") == 0:
                remove_link(current)
                junction(current, next_version.parent)

        with self.assertRaisesRegex(ImportBlocked, "版本"):
            self.open_session(tool, switch)
        self.assertEqual(snapshot(version / FIRST)[0], before)
        remove_link(current)
        junction(current, version.parent)
        before_account = snapshot(account, allow_links=True)[0]
        session = self.open_session(tool)
        plan = tool.preview(self.key(tool), "change", PLAYER_B, session=session)
        self.assertEqual(plan["backup_scope"], str(account))
        self.commit(tool, plan, PLAYER_B, session=session)
        report = json.loads(Path(plan["backup_manifest"]).read_bytes())
        self.assertEqual(report["entries"], before_account)
        remove_link(current)
        junction(current, next_version.parent)
        switched = self.author(logical)
        with self.assertRaisesRegex(ImportBlocked, "重新进入工具"):
            switched.preview(self.key(switched), "change", PLAYER_B, session=session)

    def test_cleanup_group_boundaries_legacy_busy_and_partial_retry(self):
        (self.download / "original.dat").write_bytes(b"keep download")
        first = scan_batch(self.download, self.staging).parent
        second = scan_batch(self.download, self.staging).parent
        incomplete = self.staging / "livery-batch-incomplete"
        incomplete.mkdir()
        unknown = self.staging / "unrecognized"
        unknown.mkdir()
        (unknown / "protected").touch()
        tool = self.author()
        session = self.open_session(tool)
        modern = Path(session["backup_manifest"]).parent

        second_save = self.root / "copy2" / "ContainersRoot"
        second_save.mkdir(parents=True)
        (second_save / "data").write_bytes(b"other account")
        old = SaveAccount(second_save, self.backup, describe_save(second_save, copy=True), "legacy-test")
        old.backup_before_scan()
        old.backup.rename(old.account_backup)
        previous = old.account_backup / "manifest.json"
        previous_report = json.loads(previous.read_bytes())
        del previous_report["batch_id"], previous_report["save_root"]
        write_report(previous, previous_report)
        legacy_lock = self.backup / f"{old.account_key}.lock"
        legacy_lock.touch()
        external = self.root / "external"
        external.mkdir()
        (external / "sentinel").touch()
        link = modern / "files" / "external-link"
        junction(link, external)
        self.addCleanup(remove_link, link)

        cache = self.cleanup()
        groups = cache.list()
        backups = {Path(item["path"]): item for item in groups["backup"]["items"]}
        staging = {Path(item["path"]): item for item in groups["staging"]["items"]}
        self.assertEqual(backups[old.account_backup]["status"], "ready")
        self.assertEqual(staging[incomplete]["status"], "invalid")
        self.assertEqual(staging[unknown]["status"], "invalid")
        self.assertIn({"path": "files/external-link", "kind": "link", "size": None},
                      cache.detail("backup", backups[modern]["id"])["files"])
        first_id, second_id = staging[first]["id"], staging[second]["id"]
        ids = [first_id, second_id]
        preview = cache.preview("staging", ids)
        self.assertEqual(preview["count"], 2)
        with cache_guard(second), ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(cache.delete, "staging", ids, preview["token"])
            with self.assertRaises(CacheBusy):
                future.result()
        (first / "a-old.sha256").touch()
        with self.assertRaisesRegex(ImportBlocked, "重新预览"):
            cache.delete("staging", ids, preview["token"])

        unlink = Path.unlink

        def partial_failure(path, *args, **kwargs):
            if path == first / "a-old.sha256":
                raise PermissionError("temporary denial")
            return unlink(path, *args, **kwargs)

        preview = cache.preview("staging", ids)
        with patch.object(Path, "unlink", partial_failure):
            result = cache.delete("staging", ids, preview["token"])
        self.assertEqual([item["status"] for item in result["items"]], ["failed", "deleted"])
        self.assertFalse((first / "manifest.json").exists())
        self.assertIn("temporary denial", result["items"][0]["reason"])
        reopened = self.cleanup()
        unexpected = first / "new-file"
        unexpected.touch()
        with self.assertRaisesRegex(ImportBlocked, "新增或被替换"):
            reopened.preview("staging", [first_id])
        unexpected.unlink()
        retry = reopened.preview("staging", [first_id])
        self.assertEqual(retry["items"][0]["status"], "partial")
        self.assertEqual(reopened.delete("staging", [first_id], retry["token"])["deleted"], 1)
        self.assertTrue(modern.exists())
        self.assertTrue(old.account_backup.exists())
        self.assertTrue(self.staging.exists())
        backup_ids = [backups[modern]["id"], backups[old.account_backup]["id"]]
        preview = cache.preview("backup", backup_ids)
        self.assertEqual(cache.delete("backup", backup_ids, preview["token"])["deleted"], 2)
        for path in (incomplete, unknown, self.backup, legacy_lock, external / "sentinel",
                     self.download / "original.dat", self.save / FIRST):
            self.assertTrue(path.exists(), path)


if __name__ == "__main__":
    unittest.main()
