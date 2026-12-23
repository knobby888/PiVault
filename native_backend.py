"""Native app adapter: reuses the original backup and restore implementation."""
import fcntl
import http.server
import os
import secrets
import threading
from pathlib import Path
import app

VERSION = "2.0.0-beta.2"


class NativeManager(app.Manager):
    stopping = False

    def scheduler_tick(self, current=None):
        with self.lock:
            if not self.stopping:
                super().scheduler_tick(current)


class NativeHandler(app.Handler):
    def do_GET(self):
        if self.path == "/api/native/ping":
            if not self.trusted():
                self.respond(403, {"error": "Invalid host"})
            else:
                self.respond(200, {"version": VERSION, "install": str(app.BASE),
                                   "stopping": self.server.manager.stopping})
            return
        super().do_GET()

    def do_POST(self):
        m = self.server.manager
        with m.lock:
            if self.path == "/api/native/stop":
                if (not self.trusted() or
                    self.headers.get("Origin") != "http://" + self.headers.get("Host", "") or
                    not secrets.compare_digest(self.headers.get("X-Pi-Vault-Token", ""), self.server.token)):
                    self.respond(403, {"error": "Request blocked"})
                    return
                if m.restore.busy() or any(m.is_active(d["id"]) for d in m.devices):
                    self.respond(409, {"error": "Finish all backup and restore jobs first."})
                    return
                m.stopping = True
                self.respond(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if m.stopping:
                self.respond(503, {"error": "Pi Vault is stopping."})
                return
            # Serialize mutations against a graceful shutdown, including restore
            # preparation. The original manager's RLock is reentrant.
            super().do_POST()


def main():
    if os.geteuid() == 0:
        raise SystemExit("Pi Vault must not run as root.")
    os.umask(0o077)
    app.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (app.STATE_DIR / "instance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another Pi Vault process is running.")
        with http.server.ThreadingHTTPServer(("127.0.0.1", app.PORT), NativeHandler) as server:
            server.manager = NativeManager()
            server.token = secrets.token_hex(32)
            print("Pi Vault native backend ready.", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
