"""Native app adapter: reuses the original backup and restore implementation."""
import fcntl
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path
import app

VERSION = "2.0.0-beta.7"


class NativeManager(app.Manager):
    stopping = False

    def reveal_latest(self, identity):
        """Reveal a catalogue-verified backup, not a caller-supplied path."""
        if sys.platform != "darwin":
            raise ValueError("Show Backup in Finder is available on macOS only.")
        if not isinstance(identity, str) or not app.ID_RE.fullmatch(identity):
            raise ValueError("Invalid Raspberry Pi ID.")
        self.check_storage()
        device = self.get(identity)
        folder = self.folder(device)
        if folder.is_symlink() or folder.resolve().parent != self.backup_dir.resolve():
            raise ValueError("Backup folder is not a trusted device folder.")
        backups = self.backups(device)
        if not backups:
            raise ValueError("No verified backup found for this Raspberry Pi.")
        image = folder / backups[0]["file"]
        if image.is_symlink() or not image.is_file():
            raise ValueError("Backup is no longer available. Refresh and try again.")
        # The user-level launch agent belongs to the logged-in GUI session.
        # Pass an absolute path as a separate argument; never open the image
        # itself, invoke a shell, or request administrator privileges.
        try:
            subprocess.run(["/usr/bin/open", "-R", str(image.resolve(strict=True))],
                           check=True, capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Finder could not reveal this backup. Check that the backup drive is connected.") from exc
        return image.name

    def activity(self):
        """Small, local status response for the macOS menu bar (no image scans)."""
        with self.lock:
            active = []
            overdue = 0
            failed = 0
            current = app.local_now()
            for d in self.devices:
                j = self.jobs.get(d["id"], {})
                if self.is_active(d["id"]):
                    total, done = j.get("total", 0), j.get("done", 0)
                    active.append({"name":d.get("name", "Raspberry Pi"), "stage":"Cancelling" if j.get("cancel_requested") else j["stage"],
                                   "kind":j.get("kind", "backup"),
                                   "percent":min(100, max(0, round(100 * done / total))) if total else None})
                if app.schedule_status(d, current)["overdue"]:
                    overdue += 1
                if d.get("last_result", {}).get("stage") == "Failed":
                    failed += 1
            restore = self.restore.status()
            if restore and restore.get("stage") not in {"Complete", "Failed", "Cancelled", "Expired"}:
                total, done = restore.get("total", 0), restore.get("done", 0)
                active.insert(0, {"name":"SD card restore", "stage":restore.get("stage", "Restoring"),
                                  "kind":"restore",
                                  "percent":min(100, max(0, round(100 * done / total))) if total else None})
            return {"active":active, "overdue":overdue, "failed":failed,
                    "restore_failed":restore.get("stage") == "Failed" if restore else False,
                    "stopping":self.stopping}

    def scheduler_tick(self, current=None):
        with self.lock:
            if not self.stopping:
                super().scheduler_tick(current)


class NativeHandler(app.Handler):
    def do_GET(self):
        if self.path == "/api/native/activity":
            if not self.trusted():
                self.respond(403, {"error":"Invalid host"})
            else:
                self.respond(200, self.server.manager.activity())
            return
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
            if self.path == "/api/native/reveal":
                if (not self.trusted() or
                    self.headers.get("Origin") != "http://" + self.headers.get("Host", "") or
                    not secrets.compare_digest(self.headers.get("X-Pi-Vault-Token", ""), self.server.token)):
                    self.respond(403, {"error": "Request blocked"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1024 or self.headers.get_content_type() != "application/json":
                        raise ValueError("Invalid request")
                    raw = json.loads(self.rfile.read(length))
                    if not isinstance(raw, dict) or set(raw) != {"id"}:
                        raise ValueError("Invalid request")
                    filename = m.reveal_latest(raw["id"])
                    self.respond(200, {"ok": True, "file": filename})
                except (ValueError, KeyError, TypeError) as exc:
                    self.respond(400, {"error": str(exc)})
                except (OSError, RuntimeError) as exc:
                    self.respond(409, {"error": str(exc)})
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
