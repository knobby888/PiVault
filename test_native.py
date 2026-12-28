import datetime as dt
import http.server
import gzip
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from unittest.mock import patch

import app
import native_backend as n
import native_service as service


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.manager = n.NativeManager(root / "state", root / "backups", start=False)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), n.NativeHandler)
        self.server.manager = self.manager
        self.server.token = "test-token"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def request(self, path, token=None, origin=None, body=None):
        headers = {}
        data = None
        if token is not None:
            headers = {"Origin": origin or self.url, "X-Pi-Vault-Token": token,
                       "Content-Type": "application/json"}
            data = json.dumps({} if body is None else body).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, data=data, headers=headers), timeout=3) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def reveal_device(self, name, host):
        return self.manager.upsert({"name": name, "host": host, "user": "pi", "enabled": False})

    def add_image(self, device, filename, verified=True):
        folder = self.manager.folder(device)
        folder.mkdir(exist_ok=True)
        path = folder / filename
        path.write_bytes(gzip.compress(b"test image"))
        path.with_name(filename + ".json").write_text(json.dumps({
            "device_id": device["id"], "file": filename,
            "verified": verified, "compressed_bytes": path.stat().st_size,
            "raw_bytes": len(b"test image"), "sha256_uncompressed": hashlib.sha256(b"test image").hexdigest(),
        }))
        return path

    def test_reveal_latest_verified_for_requested_pi(self):
        d = self.reveal_device("Homebridge", "pi.local")
        other = self.reveal_device("Other Pi", "other.local")
        self.add_image(d, "20260101T123456123456Z-12345678.img.gz")
        latest = self.add_image(d, "Homebridge_2026-01-02_12-34-56-123456Z-12345678.img.gz")
        self.add_image(d, "Homebridge_2026-01-03_12-34-56-123456Z-12345678.img.gz", False)
        self.add_image(other, "Other_2026-01-04_12-34-56-123456Z-12345678.img.gz")
        (latest.parent / "Abandoned.img.gz.partial").write_bytes(b"partial")
        with patch.object(n.sys, "platform", "darwin"), patch.object(n.subprocess, "run") as launch:
            code, result = self.request("/api/native/reveal", "test-token", body={"id": d["id"]})
            self.assertEqual(code, 200)
            self.assertEqual(result["file"], latest.name)
            launch.assert_called_once_with(["/usr/bin/open", "-R", str(latest.resolve())],
                                           check=True, capture_output=True, timeout=5)

    def test_reveal_empty_or_removed_image_never_opens_finder(self):
        d = self.reveal_device("Pi", "pi.local")
        with patch.object(n.sys, "platform", "darwin"), patch.object(n.subprocess, "run") as launch:
            self.assertEqual(self.request("/api/native/reveal", "test-token", body={"id": d["id"]})[0], 400)
            image = self.add_image(d, "Pi_2026-01-02_12-34-56-123456Z-12345678.img.gz")
            image.unlink()
            self.assertEqual(self.request("/api/native/reveal", "test-token", body={"id": d["id"]})[0], 400)
            launch.assert_not_called()

    def test_reveal_authentication_and_path_rejection(self):
        d = self.reveal_device("Pi", "pi.local")
        with patch.object(n.sys, "platform", "darwin"), patch.object(n.subprocess, "run") as launch:
            req = {"id": d["id"]}
            self.assertEqual(self.request("/api/native/reveal", "wrong", body=req)[0], 403)
            self.assertEqual(self.request("/api/native/reveal", "test-token", "https://evil.invalid", req)[0], 403)
            for raw in ({"id": "../etc"}, {"id": d["id"], "path": "/etc/passwd"}, {"id": "a"*32}, []):
                self.assertEqual(self.request("/api/native/reveal", "test-token", body=raw)[0], 400)
            launch.assert_not_called()

    def test_reveal_rejects_symlink_device_folder(self):
        d = self.reveal_device("Pi", "pi.local")
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        self.manager.folder(d).symlink_to(outside, target_is_directory=True)
        with patch.object(n.sys, "platform", "darwin"), patch.object(n.subprocess, "run") as launch:
            self.assertEqual(self.request("/api/native/reveal", "test-token", body={"id": d["id"]})[0], 400)
            launch.assert_not_called()

    def test_reveal_failure_and_non_mac(self):
        d = self.reveal_device("Pi", "pi.local")
        self.add_image(d, "Pi_2026-01-02_12-34-56-123456Z-12345678.img.gz")
        with patch.object(n.sys, "platform", "linux"), patch.object(n.subprocess, "run") as launch:
            self.assertEqual(self.request("/api/native/reveal", "test-token", body={"id": d["id"]})[0], 400)
            launch.assert_not_called()
        with patch.object(n.sys, "platform", "darwin"), patch.object(n.subprocess, "run", side_effect=OSError("Finder unavailable")):
            code, result = self.request("/api/native/reveal", "test-token", body={"id": d["id"]})
            self.assertEqual(code, 409)
            self.assertIn("Finder could not reveal", result["error"])

    def test_bulk_endpoint_respects_exclusion_and_request_protection(self):
        included = self.reveal_device("Included", "included.example")
        excluded = self.manager.upsert({"name":"Excluded", "host":"excluded.example", "user":"pi",
                                        "include_in_backup_all": False})
        self.assertEqual(self.request("/api/backup-all", "wrong")[0], 403)
        self.assertEqual(self.request("/api/backup-all", "test-token", "https://evil.invalid")[0], 403)
        self.assertTrue(self.manager.q.empty())
        self.assertEqual(self.request("/api/backup-all", "test-token"), (200, {"ok": True, "queued": 1}))
        self.assertEqual(self.manager.q.get_nowait(), included["id"])
        self.assertFalse(self.manager.is_active(excluded["id"]))
        self.assertEqual(self.request("/api/backup-all", "test-token")[1]["queued"], 0)
        self.assertEqual(self.request("/api/action", "test-token", body={"id":excluded["id"], "action":"backup"})[0], 200)

    def test_nas_connect_requires_token_and_rejects_embedded_credentials(self):
        with patch.object(app.nas_storage,"connect") as connect:
            body={"url":"smb://nas.example/Backups"}
            self.assertEqual(self.request("/api/nas/connect", "wrong", body=body)[0],403)
            self.assertEqual(self.request("/api/nas/connect", "test-token", "https://evil.invalid", body)[0],403)
            self.assertEqual(self.request("/api/nas/connect", "test-token", body={"url":"smb://user:pass@nas.example/Backups"})[0],400)
            connect.assert_not_called()
            self.assertEqual(self.request("/api/nas/connect","test-token",body=body)[0],200)
            connect.assert_called_once_with(body["url"])

    def test_native_ping_and_legacy_dashboard(self):
        code, data = self.request("/api/native/ping")
        self.assertEqual(code, 200)
        self.assertEqual(data["version"], n.VERSION)
        self.assertEqual(data["install"], str(app.BASE))
        self.assertEqual(self.request("/api/state")[1]["devices"], [])

    def test_stop_rejects_bad_token_or_origin(self):
        self.assertEqual(self.request("/api/native/stop", "wrong")[0], 403)
        self.assertEqual(self.request("/api/native/stop", "test-token", "https://evil.invalid")[0], 403)
        self.assertFalse(self.manager.stopping)

    def test_stop_refuses_restore(self):
        with patch.object(self.manager.restore, "busy", return_value=True):
            self.assertEqual(self.request("/api/native/stop", "test-token")[0], 409)
        self.assertFalse(self.manager.stopping)

    def test_stop_refuses_backup(self):
        self.manager.devices = [{"id": "a" * 32}]
        self.manager.jobs["a" * 32] = {"stage": "Imaging"}
        self.assertEqual(self.request("/api/native/stop", "test-token")[0], 409)
        self.assertFalse(self.manager.stopping)

    def test_idle_stop(self):
        self.assertEqual(self.request("/api/native/stop", "test-token")[0], 200)
        self.assertTrue(self.manager.stopping)
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())

    def test_scheduler_does_not_queue_when_stopping(self):
        self.manager.stopping = True
        with patch.object(app.Manager, "scheduler_tick") as parent:
            self.manager.scheduler_tick()
            parent.assert_not_called()

    def test_mutations_blocked_after_stop(self):
        self.manager.stopping = True
        self.assertEqual(self.request("/api/action", "test-token")[0], 503)

    def test_service_rejects_other_install(self):
        with patch.object(service, "ping", return_value={"version": n.VERSION, "install": "/other"}):
            with self.assertRaises(RuntimeError):
                service.ours()

    def test_login_definition_unprivileged_and_runtime_pinned(self):
        data = service.definition()
        self.assertEqual(data["ProgramArguments"][0], service.sys.executable)
        self.assertEqual(data["Label"], service.LABEL)
        self.assertFalse(data["KeepAlive"])
        self.assertNotIn("sudo", data["ProgramArguments"])


    def test_activity_endpoint_reports_backup_progress_and_queued(self):
        d = self.manager.upsert({"name":"Office Pi","host":"pi.local","user":"pi","enabled":False})
        self.manager.jobs[d["id"]] = {"stage":"Imaging","kind":"backup","done":25,"total":100}
        code, activity = self.request("/api/native/activity")
        self.assertEqual(code, 200)
        self.assertEqual(activity["active"], [{"name":"Office Pi","stage":"Imaging","kind":"backup","percent":25}])
        self.assertNotIn("token", activity)
        self.assertNotIn("storage", activity)

    def test_activity_reports_due_retry_and_restore(self):
        with patch.object(app, "local_now", return_value=dt.datetime(2026, 12, 23, 1)):
            self.manager.upsert({"name":"Pi","host":"pi.local","user":"pi","enabled":True})
        with patch.object(app, "local_now", return_value=dt.datetime(2026, 12, 23, 3)), \
                patch.object(self.manager.restore, "status", return_value={"stage":"Writing","total":100,"done":75}):
            result = self.request("/api/native/activity")[1]
        self.assertEqual(result["overdue"], 1)
        self.assertEqual(result["active"][0]["kind"], "restore")
        self.assertEqual(result["active"][0]["percent"], 75)

    def test_failure_ids_survive_restart_and_distinguish_new_failures(self):
        d = self.reveal_device("Pi", "pi.local")
        other = self.reveal_device("Other Pi", "other.local")
        failure = {"stage":"Failed", "at":"2026-12-27T10:00:00+00:00", "message":"Connection lost"}
        d["last_result"] = dict(failure)
        other["last_result"] = dict(failure)
        self.manager.save()
        # Real persisted restore-status and request files from an earlier job.
        req = self.manager.restore.request
        status = self.manager.restore.status_file
        app.atomic_json(req, {"job":"a"*32})
        app.atomic_json(status, {"job":"a"*32, "stage":"Failed", "message":"Permission denied"})
        first = self.request("/api/native/activity")[1]
        self.assertEqual(first["failed"], 2)
        self.assertTrue(first["restore_failed"])
        self.assertEqual(len(set(first["backup_failure_ids"])), 2)
        self.assertTrue(first["restore_failure_id"])
        self.assertEqual(self.request("/api/native/activity")[1], first)
        restarted = n.NativeManager(self.manager.state_dir, self.manager.backup_dir, start=False)
        self.assertEqual(restarted.activity(), first)
        # New failures with identical message and timestamp still get new IDs.
        d["last_result"]["result_id"] = "b"*32
        app.atomic_json(req, {"job":"c"*32})
        app.atomic_json(status, {"job":"c"*32, "stage":"Failed", "message":"Permission denied"})
        second = self.manager.activity()
        self.assertNotEqual(second["backup_failure_ids"][0], first["backup_failure_ids"][0])
        self.assertEqual(second["backup_failure_ids"][1], first["backup_failure_ids"][1])
        self.assertNotEqual(second["restore_failure_id"], first["restore_failure_id"])
        # Successful jobs no longer supply a warning; the original status is
        # not edited by any activity poll.
        d["last_result"] = {"stage":"Complete"}
        app.atomic_json(status, {"job":"c"*32, "stage":"Complete"})
        final = self.manager.activity()
        self.assertEqual(final["failed"], 1)
        self.assertFalse(final["restore_failed"])
        self.assertIsNone(final["restore_failure_id"])
        self.assertEqual(other["last_result"], failure)

    @unittest.skipUnless(shutil.which("swiftc"), "Swift compiler required")
    def test_native_warning_acknowledgement_model(self):
        # Compile the actual Foundation-only activity model used by the app.
        # This also runs in the Intel macOS build before packaging.
        source = Path(__file__).with_name("PiVaultMac.swift").read_text()
        models = source[source.index("private struct JobInfo:"):source.index("private struct UpdateInfo:")]
        checks = """
func verify() throws {
    let old = ActivityInfo(active: [], overdue: 0, failed: 1, restore_failed: true,
        stopping: false, backup_failure_ids: ["backup1"], restore_failure_id: "restore1")
    let acknowledged = old.failureIDs
    precondition(old.unacknowledgedBackups([]) == 1)
    precondition(old.unacknowledgedRestore([]))
    precondition(old.unacknowledgedBackups(acknowledged) == 0)
    precondition(!old.unacknowledgedRestore(acknowledged))
    let next = ActivityInfo(active: [], overdue: 1, failed: 1, restore_failed: true,
        stopping: false, backup_failure_ids: ["backup2"], restore_failure_id: "restore2")
    precondition(next.unacknowledgedBackups(acknowledged) == 1)
    precondition(next.unacknowledgedRestore(acknowledged))
    precondition(next.overdue == 1)
    let legacy = ActivityInfo(active: [], overdue: 0, failed: 1, restore_failed: true,
        stopping: false, backup_failure_ids: nil, restore_failure_id: nil)
    precondition(legacy.unacknowledgedBackups(acknowledged) == 1)
    precondition(legacy.unacknowledgedRestore(acknowledged))
    let suite = "PiVaultTests." + UUID().uuidString
    let prefs = UserDefaults(suiteName: suite)!
    defer { prefs.removePersistentDomain(forName: suite) }
    prefs.set(Array(acknowledged).sorted(), forKey: "AcknowledgedFailureIDs")
    let reloaded = Set(UserDefaults(suiteName: suite)!.stringArray(forKey: "AcknowledgedFailureIDs") ?? [])
    precondition(reloaded == acknowledged)
}
try verify()
"""
        path = Path(self.tmp.name) / "WarningCheck.swift"
        binary = path.with_suffix("")
        path.write_text("import Foundation\n" + models + checks)
        subprocess.run(["swiftc", str(path), "-o", str(binary)], check=True,
                       capture_output=True, timeout=90)
        subprocess.run([str(binary)], check=True, capture_output=True, timeout=15)

    def test_upgrade_stops_same_path_old_service_gracefully(self):
        old = {"version":"2.0.0-beta.3", "install":str(service.BASE)}
        new = {"version":n.VERSION, "install":str(service.BASE)}
        with patch.object(service, "ping", side_effect=[old,new]), \
                patch.object(service, "graceful_stop") as stop, patch.object(service, "ensure_login_menu"):
            service.start()
            stop.assert_called_once_with(old)

    def test_upgrade_never_stops_other_path_or_newer_version(self):
        for p in ({"version":"2.0.0-beta.3", "install":"/another/app"},
                  {"version":"2.0.0-beta.99", "install":str(service.BASE)}):
            with patch.object(service, "ping", return_value=p), patch.object(service,"graceful_stop") as stop:
                with self.assertRaises(RuntimeError):
                    service.start()
                stop.assert_not_called()

    def test_graceful_stop_refuses_when_previous_service_busy(self):
        old = {"version":"2.0.0-beta.3", "install":str(service.BASE)}
        with patch.object(service, "ping", return_value=old), \
                patch.object(service, "api", side_effect=[{"token":"safe-test"}, urllib.error.HTTPError(
                    "http://localhost",409,"Busy",{},__import__("io").BytesIO(b'{"error":"Finish all jobs first."}'))]), \
                patch.object(service, "launchctl") as launchctl:
            with self.assertRaisesRegex(RuntimeError, "Finish all jobs first"):
                service.graceful_stop(old)
            launchctl.assert_not_called()

    def test_menu_login_definition_no_superuser(self):
        bundle = Path(self.tmp.name) / "Pi Vault.app"
        base = bundle / "Contents/Resources/Engine"
        base.mkdir(parents=True)
        binary = bundle / "Contents/MacOS/PiVault"
        binary.parent.mkdir()
        binary.touch()
        with patch.object(service, "BASE", base):
            d = service.menu_definition()
        self.assertEqual(d["ProgramArguments"], ["/usr/bin/open","-g","-a",str(bundle),"--args","--background"])
        self.assertTrue(d["RunAtLoad"])
        self.assertFalse(d["KeepAlive"])
