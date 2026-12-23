import http.server
import json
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

    def request(self, path, token=None, origin=None):
        headers = {}
        data = None
        if token is not None:
            headers = {"Origin": origin or self.url, "X-Pi-Vault-Token": token,
                       "Content-Type": "application/json"}
            data = b"{}"
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, data=data, headers=headers), timeout=3) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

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
