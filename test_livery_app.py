import json
import os
import subprocess
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dedupe_liveries import write_report
from livery_app import Launcher, inspect_batch
from livery_settings import Settings, SettingsStore, appearance, parse_settings
from review_liveries import ReviewConflict, make_handler
from test_review_liveries import make_header
from test_unpack_liveries import zip_bytes


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("livery_metadata.online_car_names", return_value={}))
        self.enterContext(patch("import_liveries.game_running", return_value=False))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local")}))
        self.enterContext(patch("livery_app.detect_saves", return_value=([], [])))
        self.source = self.root / "下载目录"
        self.source.mkdir()
        self.save = self.root / "存档副本" / "ContainersRoot"
        self.save.mkdir(parents=True)
        self.staging = self.root / "暂存目录"
        self.backup = self.root / "备份目录"
        self.store = SettingsStore()
        self.store.save(replace(Settings(), staging_root=self.staging, backup_root=self.backup), None)
        self.worker = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.launcher = Launcher(self.store, None, self.worker)
        self.target = "Livery_0042_20261122142554"
        with (self.source / "下载.zip").open("wb") as archive:
            archive.write(zip_bytes({
                f"{self.target}/header": make_header("星空"),
                f"{self.target}/C_livery": b"body",
                f"{self.target}/bigThumb.webp": b"thumb",
            }))

    def request_for(self, mode):
        data = {"mode": mode, "source": str(self.source), "staging": str(self.staging)}
        if mode in {"full", "dedupe"}:
            data.update(save=str(self.save), save_copy=True)
        if mode == "full":
            data["backup"] = str(self.backup)
        return self.confirm(data)

    def confirm(self, data):
        return {**data, "id": str(uuid.uuid4()), "confirmation": self.launcher.preview(data)}

    def wait_for(self, job_id):
        deadline = time.monotonic() + 8
        while (job := self.launcher.job_state(job_id))["status"] == "running":
            self.assertLess(time.monotonic(), deadline, job)
            time.sleep(0.02)
        return job

    def test_dynamic_compensation_defaults_on_and_persists_false(self):
        self.assertTrue(parse_settings({"schema_version": 1}).dynamic_compensation)
        snapshot = self.store.load()
        self.assertTrue(snapshot.settings.dynamic_compensation)
        self.store.save(replace(snapshot.settings, dynamic_compensation=False), snapshot.revision)
        self.assertFalse(SettingsStore(self.store.directory).load().settings.dynamic_compensation)
        for invalid in (0, "false", None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "动态补偿"):
                parse_settings({"schema_version": 1, "dynamic_compensation": invalid})

    def test_car_cdn_setting_persists_and_can_be_cleared(self):
        url = "https://mirror.example/fh6/cars.json"
        self.assertIsNone(parse_settings({"schema_version": 1}).cars_cdn_url)
        snapshot = self.store.load()
        saved = self.store.save(replace(snapshot.settings, cars_cdn_url=" " + url + " "), snapshot.revision)
        self.assertEqual(SettingsStore(self.store.directory).load().settings.cars_cdn_url, url)
        for invalid in ("file:///cars.json", "cars.json", "https://", "https://host:abc/cars.json"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.save(replace(saved.settings, cars_cdn_url=invalid), saved.revision)
        cleared = self.store.save(replace(saved.settings, cars_cdn_url=""), saved.revision)
        self.assertIsNone(cleared.settings.cars_cdn_url)

    def test_appearance_defaults_and_custom_color_survive_a_restart(self):
        legacy = parse_settings({"schema_version": 1})
        with patch("livery_settings.windows_accent", return_value="#0078d4"):
            self.assertEqual(appearance(legacy), {"mode": "system", "color": "#0078d4"})
        snapshot = self.store.load()
        custom = replace(snapshot.settings, theme_mode="dark", theme_source="custom", theme_color="#CC3366")
        self.store.save(custom, snapshot.revision)
        reopened = SettingsStore(self.store.directory).load()
        self.assertEqual(appearance(reopened.settings), {"mode": "dark", "color": "#cc3366"})
        with self.assertRaises(ValueError):
            self.store.save(replace(custom, theme_color="red"), reopened.revision)
        reset = self.store.save(Settings(), reopened.revision)
        with patch("livery_settings.windows_accent", return_value=None):
            self.assertEqual(appearance(reset.settings), {"mode": "system", "color": None})

    def test_standalone_review_card_preview(self):
        request = self.request_for("full")
        self.launcher.start(request)
        job = self.wait_for(request["id"])
        review = self.launcher.review_session(job["result"]["review"].split("/")[1])
        with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(review, "/session/")) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                prefix = origin + "/session/"
                with urlopen(prefix + "api/review", timeout=4) as response:
                    self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
                    report = json.load(response)
                self.assertEqual(report["preview_url"], "preview.html")
                source = report["candidates"][0]["card"]["preview"]
                self.assertEqual(Path(source["file"]).read_bytes(), b"body")
                with urlopen(prefix + report["preview_url"], timeout=4) as response:
                    self.assertIn("frame-ancestors 'self'", response.headers["Content-Security-Policy"])
                headers = {"Content-Type": "application/json", "Origin": origin}
                body = json.dumps({**source, "id": str(uuid.uuid4())}).encode()
                with patch("livery_preview.PreviewTool.load", return_value=b"packet") as load:
                    url = prefix + "api/preview-3d/load"
                    with urlopen(Request(url, body, headers), timeout=4) as response:
                        self.assertEqual(response.read(), b"packet")
                    load.assert_called_once_with(json.loads(body))
            finally:
                server.shutdown()
                thread.join()

    def test_full_start_is_idempotent_and_history_preserves_review_phase(self):
        request = self.request_for("full")
        self.assertEqual(request["confirmation"]["account"], str(self.save))
        self.assertFalse(self.staging.exists())
        self.launcher.start(request)
        self.launcher.start(request)
        job = self.wait_for(request["id"])
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(self.launcher.start(request), job)
        self.assertEqual(len(list(self.staging.iterdir())), 1)
        self.assertFalse((self.save / self.target).exists())

        with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(None, "/session/", launcher=self.launcher)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                prefix = origin + "/session/"
                review_url = prefix + job["result"]["review"] + "api/review"

                def call(url, payload=None, *, same_origin=True):
                    headers = {"Content-Type": "application/json"}
                    if same_origin:
                        headers["Origin"] = origin
                    body = json.dumps(payload).encode() if payload is not None else None
                    with urlopen(Request(url, body, headers), timeout=4) as response:
                        return json.load(response)

                with self.assertRaises(HTTPError) as forbidden:
                    call(prefix + "api/start", request, same_origin=False)
                self.assertEqual(forbidden.exception.code, 403)
                self.assertEqual(call(review_url)["phase"], "batch")
                for action in ("complete_batch", "open_metadata", "open_import"):
                    report = call(review_url, {"action": action})
                imported = call(review_url, {"action": "commit_import", "confirmed": True,
                                             "plan_token": report["import"]["plan_token"]})
                self.assertEqual(imported["import"]["entries"][0]["author"], "绘师甲")
                source = imported["game_locations"]["imported"][0]["preview"]
                self.assertEqual(Path(source["file"]), self.save / self.target / "C_livery")
                self.assertEqual(source["body_sha256"], imported["import"]["entries"][0]["sha256"]["C_livery"])
                self.assertTrue((self.save / self.target).is_dir())
                call(review_url, {"action": "reopen_metadata"})
                info = call(prefix + "api/inspect", {"manifest": job["manifest"]})
                self.assertTrue(info["imported"])
                self.assertEqual(info["stage"], "metadata")
                history = call(review_url + "?history=1")
                self.assertTrue(history["history_only"])
                self.assertEqual(history["game_locations"]["imported"][0]["target_name"], self.target)
                self.assertEqual(history["game_locations"]["imported"][0]["author"], "绘师甲")
                navigator_url = prefix + "api/navigator"
                view = call(navigator_url, {"action": "load", "save": str(self.save), "copy": True})
                self.assertEqual(view["entries"][0]["key"], self.target)
                query = {"action": "search", "page": view["page"], "field": "涂装名", "query": "星",
                         "field2": "作者", "query2": "绘师"}
                self.assertEqual(call(navigator_url, query)["keys"], [self.target])
                # A manual deletion of an earlier item in the game's order shifts the imported target.
                earlier = self.save / "Livery_0041_20261122142554"
                earlier.mkdir()
                self.assertTrue(call(navigator_url, {"action": "check", "page": view["page"]})["changed"])
                refreshed = call(navigator_url, {"action": "refresh", "page": view["page"]})
                self.assertEqual(refreshed["entries"][1]["row"], 2)
                earlier.rmdir()
                locations_url = review_url.removesuffix("review") + "locations"
                locations = call(locations_url + "?revision=" + refreshed["revision"])
                self.assertEqual(locations["imported"][0]["position"], {"row": 1, "column": 1})
                with patch("import_liveries.game_running", return_value=True):
                    comparison = call(review_url.removesuffix("review") + "backup-difference")
                self.assertEqual(comparison["changes"], [{"path": self.target, "change": "added"}])
                self.assertTrue((self.save / self.target).exists())
                with self.assertRaises(HTTPError) as refused:
                    call(review_url.removesuffix("review") + "locate", {
                        "target_name": self.target, "row": 1, "column": 1, "total_columns": 1,
                    })
                self.assertEqual(refused.exception.code, 409)
                with self.assertRaises(HTTPError) as conflict:
                    call(review_url + "?history=1", {"action": "commit_import", "confirmed": True})
                self.assertEqual(conflict.exception.code, 409)
                preview = call(review_url + "?history=1", {"action": "preview_restore", "restore_kind": "full"})
                self.assertEqual(preview["restore_preview"]["target"], str(self.save))
                self.assertTrue(preview["restore_preview"]["save_is_copy"])
                call(review_url + "?history=1", {"action": "commit_restore", "restore_kind": "full",
                                               "token": preview["restore_preview"]["token"], "confirmed": True})
                self.assertFalse((self.save / self.target).exists())
                self.assertEqual(call(review_url)["phase"], "metadata")
            finally:
                server.shutdown()
                thread.join()

    def test_running_game_blocks_new_batch_even_on_a_copy(self):
        request = self.request_for("full")
        with patch("import_liveries.game_running", return_value=True):
            with self.assertRaisesRegex(ValueError, "关闭 FH6"):
                self.launcher.preview(request)
            self.launcher.start(request)
            job = self.wait_for(request["id"])
        self.assertEqual(job["status"], "error")
        self.assertFalse(self.staging.exists())

    def test_author_job_can_be_queried_and_shares_the_batch_worker(self):
        author = {"id": "author-" + uuid.uuid4().hex, "action": "open", "save": str(self.save), "save_copy": True}
        batch = self.request_for("unpack")
        entered, release = Event(), Event()
        run_author = self.launcher.run_author

        def delay_author(key, data):
            entered.set()
            release.wait(8)
            run_author(key, data)

        with patch.object(self.launcher, "run_author", side_effect=delay_author):
            try:
                initial = self.launcher.start(author, author=True)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.launcher.job_state(author["id"]), initial)
                self.assertEqual(self.launcher.start(author, author=True), initial)
                with self.assertRaises(ReviewConflict):
                    self.launcher.start({**author, "save_copy": False}, author=True)
                with self.assertRaises(ReviewConflict):
                    self.launcher.start(batch)
                self.assertIsNone(self.launcher.job_state(batch["id"]))
            finally:
                release.set()

        completed = self.wait_for(author["id"])
        self.assertEqual(completed["status"], "done", completed)
        self.assertEqual(self.launcher.start(author, author=True), completed)
        self.assertEqual(len(list(self.backup.iterdir())), 1)
        self.launcher.start(batch)
        self.assertEqual(self.wait_for(batch["id"])["status"], "done")

    def test_tools_report_bad_archive_and_continue_uses_recorded_save(self):
        (self.source / "坏包.zip").write_bytes(b"broken zip")
        unpack = self.request_for("unpack")
        self.launcher.start(unpack)
        job = self.wait_for(unpack["id"])
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["result"]["errors"][0]["source_archive"], "坏包.zip")
        manifest = Path(job["manifest"])
        self.assertEqual(inspect_batch(manifest).stage, "unpacked")
        payload = {"mode": "dedupe_existing", "manifest": str(manifest), "save": str(self.save), "save_copy": True}
        dedupe = self.confirm(payload)
        self.launcher.start(dedupe)
        checked = self.wait_for(dedupe["id"])
        self.assertEqual(checked["status"], "done", checked)
        self.assertEqual(checked["result"]["retained"], 1)
        self.assertEqual(checked["result"]["errors"], job["result"]["errors"])
        self.assertEqual(self.launcher.batch_result(manifest)["errors"], job["result"]["errors"])
        key = checked["result"]["review"].split("/")[1]
        self.assertEqual(self.launcher.review_session(key).update()["scan"]["errors"], job["result"]["errors"])
        self.assertEqual(list(self.save.iterdir()), [])

        # Model a separate interrupted batch before any review record has been written.
        tool = self.request_for("dedupe")
        self.launcher.start(tool)
        finished = self.wait_for(tool["id"])
        self.assertEqual(finished["status"], "done", finished)
        manifest = Path(finished["manifest"])
        info = inspect_batch(manifest)
        write_report(manifest.with_name("dedupe.json"), {**info.dedupe, "cleanup_complete": False})
        self.assertEqual(inspect_batch(manifest).stage, "dedupe_pending")
        resumed = self.confirm({"mode": "dedupe_existing", "manifest": str(manifest)})
        self.assertEqual(resumed["confirmation"]["save_root"], str(self.save))
        self.launcher.start(resumed)
        self.assertEqual(self.wait_for(resumed["id"])["status"], "done")
        self.assertEqual(list(self.save.iterdir()), [])

    def test_all_failed_run_keeps_manifest_and_the_settings_used_to_scan(self):
        saved = self.store.load()
        self.store.save(replace(saved.settings, unpack_max_files=1), saved.revision)
        request = self.request_for("full")
        self.launcher.start(request)
        job = self.wait_for(request["id"])
        self.assertEqual(job["status"], "done", job)
        result = job["result"]
        self.assertEqual(result["candidate_count"], 0)
        self.assertNotIn("review", result)
        self.assertEqual(result["errors"][0]["code"], "budget_exceeded")
        manifest = Path(job["manifest"])
        recorded = inspect_batch(manifest).manifest
        self.assertEqual(recorded["unpack_limits"]["max_files"], 1)
        self.assertEqual(self.launcher.batch_result(manifest)["errors"], result["errors"])
        self.assertEqual(list(self.save.iterdir()), [])

    def test_save_version_change_rejects_confirmation_before_batch_creation(self):
        account = self.root / "pgs" / "u_fixture"
        versions = [account / version / "ContainersRoot" for version in ("1", "2")]
        for version in versions:
            version.mkdir(parents=True)
        current = account / "current"

        def set_current(version):
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(current), str(version.parent)],
                               check=True, capture_output=True)
            else:
                current.symlink_to(version.parent, target_is_directory=True)

        def remove_current():
            if current.is_junction():
                current.rmdir()
            elif current.is_symlink():
                current.unlink()

        set_current(versions[0])
        self.addCleanup(remove_current)
        request = self.confirm({
            "mode": "full", "source": str(self.source), "staging": str(self.staging),
            "backup": str(self.backup), "save": str(current / "ContainersRoot"),
        })
        remove_current()
        set_current(versions[1])
        self.launcher.start(request)
        job = self.wait_for(request["id"])
        self.assertEqual(job["status"], "error")
        self.assertIn("存档版本已变化", job["error"])
        self.assertFalse(self.staging.exists())
        self.assertFalse(self.backup.exists())


if __name__ == "__main__":
    unittest.main()
