#!/usr/bin/env python3
"""Pi Vault: private, local Raspberry Pi image backup manager."""
import argparse
import calendar
import contextlib
import datetime as dt
import fcntl
import gzip
import hashlib
import http.server
import json
import os
from pathlib import Path
import plistlib
import queue
import re
import secrets
import selectors
import shutil
import subprocess
import sys
import threading
import tempfile
import tarfile
import time
import uuid
import unicodedata
import webbrowser
from restore import Restore
import nas_storage

BASE = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("PIVAULT_STATE_DIR", "~/Library/Application Support/Pi Vault")).expanduser().resolve()
BACKUP_DIR = Path(os.environ.get("PIVAULT_BACKUP_DIR", "~/PiBackups")).expanduser().resolve()
KEY = Path.home() / ".ssh/pi-vault_ed25519"
PORT = 8765
GIB = 1024**3
BUFFER = 1024**2
MIN_FREE = GIB
ID_RE = re.compile(r"^[0-9a-f]{32}$")
# Keep the original timestamp-only names readable by the catalogue.
# The named format accepts only a safe, bounded filename prefix, never paths.
STAMP_RE = re.compile(
    r"(?:(?P<legacy>[0-9]{8}T[0-9]{12})|"
    r"[A-Za-z0-9][A-Za-z0-9-]{0,59}_(?P<named>[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}-[0-9]{6}))"
    r"Z-(?P<token>[0-9a-f]{8})\.(?P<format>img|tar)\.gz\Z"
)
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,62}$")
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
ACTIVE = {"Queued", "Connecting", "Imaging", "Verifying", "Checking", "Finishing", "Copying to NAS", "Verifying NAS", "Compacting", "Verifying compact backup", "Power command", "Waiting for reboot"}
SCHEDULE_FREQUENCIES = {"daily", "weekly", "monthly"}
RETRY_SECONDS = 15 * 60

def backup_filename(device_name, timestamp=None, *, archive=False):
    """Use a readable, filesystem-safe name; keep UTC and a unique suffix."""
    ascii_name = unicodedata.normalize("NFKD", device_name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_name).strip("-")[:60].rstrip("-") or "Raspberry-Pi"
    stamp = (timestamp or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    return slug + "_" + stamp.strftime("%Y-%m-%d_%H-%M-%S-%fZ") + "-" + uuid.uuid4().hex[:8] + (".tar.gz" if archive else ".img.gz")


def backup_file_time(filename):
    """Chronological key for both formats; never sort by device-name prefix."""
    match = STAMP_RE.fullmatch(filename)
    if not match:
        raise ValueError("Invalid backup filename.")
    stamp = match["legacy"] or match["named"].replace("-", "").replace("_", "T")
    return dt.datetime.strptime(stamp, "%Y%m%dT%H%M%S%f").replace(tzinfo=dt.timezone.utc)


def local_now():
    """Naive local wall time: schedules follow the Mac's calendar, including DST."""
    return dt.datetime.now()

def schedule_key(d):
    return [bool(d.get("enabled")), d.get("frequency", "daily"), d.get("time", "02:00"),
            d.get("weekday", 0) if d.get("frequency") == "weekly" else 0,
            d.get("month_day", 1) if d.get("frequency") == "monthly" else 1]

def next_occurrence(d, after, *, inclusive=False):
    """First scheduled local wall-clock occurrence after a point in time.
    On short months, days 29–31 fall on the final calendar day."""
    after = after.replace(tzinfo=None)
    t = dt.time.fromisoformat(d["time"])
    freq = d.get("frequency", "daily")
    day = after.date()
    def allowed(candidate):
        return candidate >= after if inclusive else candidate > after
    if freq == "monthly":
        y, m = day.year, day.month
        while True:
            daynum = min(d.get("month_day", 1), calendar.monthrange(y, m)[1])
            candidate = dt.datetime.combine(dt.date(y, m, daynum), t)
            if allowed(candidate):
                return candidate
            if m == 12:
                y, m = y + 1, 1
            else:
                m += 1
    elif freq == "weekly":
        delta = (d.get("weekday", 0) - day.weekday()) % 7
        candidate = dt.datetime.combine(day + dt.timedelta(days=delta), t)
        return candidate if allowed(candidate) else candidate + dt.timedelta(days=7)
    candidate = dt.datetime.combine(day, t)
    return candidate if allowed(candidate) else candidate + dt.timedelta(days=1)

def local_datetime(value):
    """Read timestamps from verified sidecars in the current local timezone."""
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        return parsed.astimezone().replace(tzinfo=None)
    return parsed

def due_datetime(d):
    value = d.get("schedule_due")
    if not value:
        return None
    try:
        return local_datetime(value)
    except (ValueError, TypeError):
        return None

def set_due(d, value):
    d["schedule_due"] = value.isoformat(timespec="seconds") if value else None
    d.pop("schedule_retry_at", None)
    d["schedule_key"] = schedule_key(d)

def reset_schedule(d, current):
    set_due(d, next_occurrence(d, current, inclusive=True) if d.get("enabled") else None)

def schedule_status(d, current):
    due = due_datetime(d) if d.get("enabled") else None
    retry = d.get("schedule_retry_at", 0)
    return {"next_due": due.isoformat(timespec="seconds") if due else None,
            "overdue": bool(due and due <= current),
            "retry_at": dt.datetime.fromtimestamp(retry).isoformat(timespec="seconds")
                        if due and retry and retry > current.timestamp() else None}

class Cancelled(Exception):
    pass

def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")

def atomic_json(path, data):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)

def ssh_cmd(device, action):
    if action not in {"info", "image", "power-status", "reboot", "shutdown"}:
        raise ValueError("Invalid SSH operation")
    key = KEY
    if device.get("platform") == "libreelec":
        if action not in {"info", "image"}:
            raise ValueError("LibreELEC supports backup and connection tests only.")
        key = KEY.with_name("pi-vault-libreelec_ed25519")
        action = "libreelec-info" if action == "info" else "libreelec-backup"
    return ["/usr/bin/ssh", "-T", "-F", "/dev/null", "-i", str(key),
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=12",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            "-p", str(device["port"]), "-l", device["user"], device["host"], action]

def error_text(value):
    return value.decode("utf-8", "replace").strip()[-1600:]

def stop_process(proc):
    """Stop only this job's own SSH child, never a shared service."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def remote_info(device, stop=None):
    stop = stop or threading.Event()
    if stop.is_set():
        raise Cancelled("Connection cancelled")
    proc = subprocess.Popen(ssh_cmd(device, "info"), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    deadline = time.monotonic() + 35
    try:
        while True:
            if stop.is_set():
                raise Cancelled("Connection cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("SSH connection timed out")
            try:
                stdout, stderr = proc.communicate(timeout=min(.25, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        if stop.is_set():
            raise Cancelled("Connection cancelled")
        if proc.returncode:
            raise RuntimeError(error_text(stderr) or "SSH connection failed. Run the Connect script first.")
        try:
            hostname, disk, size = stdout.decode().strip().split("\t")
            size = int(size)
            if not hostname:
                raise ValueError()
            if device.get("platform") == "libreelec":
                if disk != "/storage" or size != 0:
                    raise ValueError()
            elif not disk.startswith("/dev/") or size <= 0:
                raise ValueError()
        except (ValueError, UnicodeError):
            raise RuntimeError("Unexpected Pi response. Run the Connect script again.")
        return {"hostname": hostname, "disk": disk, "bytes": size}
    finally:
        stop_process(proc)
        proc.stdout.close()
        proc.stderr.close()


def power_exchange(device, action, timeout=20):
    """Fixed restricted SSH actions only; never retry a destructive command."""
    if action not in {"power-status","reboot","shutdown"}:
        raise ValueError("Invalid power command")
    try:
        proc=subprocess.run(ssh_cmd(device,action),stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Pi did not respond") from exc
    if proc.returncode:
        raise RuntimeError(error_text(proc.stderr) or "Pi did not acknowledge the request")
    return proc.stdout.decode("ascii","strict").strip()

def power_boot_id(device):
    value=power_exchange(device,"power-status")
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",value):
        raise RuntimeError("Unexpected power-status response")
    return value


def free_space(folder):
    return folder.free() if isinstance(folder, nas_storage.ShareFolder) else shutil.disk_usage(folder).free

def read_image(device, target, total, update, stop, reserve_dir):
    """SSH stdout is raw bytes; do not allocate a tty. Verify exit status and byte count."""
    archive = device.get("platform") == "libreelec"
    start = time.monotonic()
    count = 0
    digest = hashlib.sha256()
    stderr = bytearray()
    proc = subprocess.Popen(ssh_cmd(device, "image"), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    try:
        with selectors.DefaultSelector() as sel, target.open("xb") as file:
            sel.register(proc.stdout, selectors.EVENT_READ, "data")
            sel.register(proc.stderr, selectors.EVENT_READ, "err")
            last_read = time.monotonic()
            last_update = last_read
            last_space = 0
            with gzip.GzipFile(fileobj=file, mode="wb", compresslevel=1, mtime=0, filename="") as gz:
                while sel.get_map():
                    if stop.is_set():
                        raise Cancelled("Backup cancelled")
                    events = sel.select(.25)
                    if stop.is_set():
                        raise Cancelled("Backup cancelled")
                    if time.monotonic() - last_read > 120:
                        raise RuntimeError("No image data received for 120 seconds")
                    for key, _ in events:
                        chunk = os.read(key.fileobj.fileno(), BUFFER)
                        if not chunk:
                            sel.unregister(key.fileobj)
                        elif key.data == "err":
                            stderr.extend(chunk)
                            if len(stderr) > 8192:
                                del stderr[:-8192]
                        else:
                            count += len(chunk)
                            if not archive and count > total:
                                raise RuntimeError("Pi sent more data than the detected disk size")
                            digest.update(chunk)
                            gz.write(chunk)
                            last_read = time.monotonic()
                            if count - last_space >= 64 * BUFFER:
                                if free_space(reserve_dir) < MIN_FREE:
                                    raise RuntimeError("Backup destination has less than 1 GiB free; stopping safely")
                                last_space = count
                            if last_read - last_update >= 0.5:
                                update("Imaging", count, total, count / max(last_read - start, .01))
                                last_update = last_read
            if stop.is_set():
                raise Cancelled("Backup cancelled")
            file.flush()
            os.fsync(file.fileno())
        deadline = time.monotonic() + 15
        while True:
            if stop.is_set():
                raise Cancelled("Backup cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("SSH imaging did not finish")
            try:
                code = proc.wait(timeout=min(.25, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        if stop.is_set():
            raise Cancelled("Backup cancelled")
        if code != 0:
            raise RuntimeError(error_text(stderr) or f"SSH imaging exited with status {code}")
        if not archive and count != total:
            raise RuntimeError(f"Incomplete image: received {count:,} of {total:,} bytes")
        if archive and count == 0:
            raise RuntimeError("LibreELEC returned an empty archive")
        update("Imaging", count, total, count / max(time.monotonic() - start, .01))
        return (digest.hexdigest(), count) if archive else digest.hexdigest()
    finally:
        stop_process(proc)
        proc.stdout.close()
        proc.stderr.close()

def verify_image(path, total, expected, update, stop):
    start = time.monotonic()
    last = start
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as source, gzip.GzipFile(fileobj=source, mode="rb") as file:
        while True:
            if stop.is_set():
                raise Cancelled("Verification cancelled")
            chunk = file.read(BUFFER)
            if not chunk:
                break
            digest.update(chunk)
            count += len(chunk)
            if count > total:
                raise RuntimeError("Image exceeds expected size")
            t = time.monotonic()
            if t - last > .5:
                update("Verifying", count, total, count / max(t-start, .01))
                last = t
    if count != total or digest.hexdigest() != expected:
        raise RuntimeError("Image verification failed: size or SHA-256 mismatch")
    update("Verifying", total, total, total / max(time.monotonic()-start, .01))

def verify_settings_archive(path, stop):
    """Inspect, never extract, the native-compatible settings tar."""
    roots = {"storage/.kodi", "storage/.config", "storage/.cache"}
    seen = set()
    links = set()
    with path.open("rb") as source, tarfile.open(fileobj=source, mode="r|gz") as archive:
        for member in archive:
            if stop.is_set():
                raise Cancelled("Verification cancelled")
            name = member.name.rstrip("/")
            parts = name.split("/")
            root = "/".join(parts[:2])
            if root not in roots or any(p in {"", ".", ".."} for p in parts):
                raise RuntimeError("Unexpected LibreELEC archive path")
            if name in seen or any("/".join(parts[:i]) in links for i in range(1,len(parts))):
                raise RuntimeError("Unsafe duplicate or linked archive path")
            if name == root and not member.isdir():
                raise RuntimeError("Invalid LibreELEC settings directory")
            if not (member.isdir() or member.isfile() or member.issym() or member.islnk()):
                raise RuntimeError("Unsupported settings archive member")
            if member.issym():
                links.add(name)
            if member.islnk():
                # Tar hardlinks may reference an earlier regular entry only.
                if member.linkname not in seen or member.linkname in links:
                    raise RuntimeError("Unsafe archive hardlink")
                links.add(name)
            seen.add(name)
    if not roots.issubset(seen):
        raise RuntimeError("LibreELEC archive is missing settings directories")


def validate_device(raw, old=None):
    name = str(raw.get("name", "")).strip()
    host = str(raw.get("host", "")).strip()
    user = str(raw.get("user", "")).strip()
    if not name or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError("Enter a device name (1–80 characters).")
    if not HOST_RE.fullmatch(host) or not USER_RE.fullmatch(user):
        raise ValueError("Enter an IPv4 address or hostname and a valid SSH username.")
    try:
        port = int(raw.get("port", 22))
        keep = int(raw.get("keep", 7))
    except (ValueError, TypeError):
        raise ValueError("Invalid port or retention.")
    if not 1 <= port <= 65535 or not 1 <= keep <= 90:
        raise ValueError("Port must be 1–65535 and retention 1–90.")
    schedule = str(raw.get("time", "02:00"))
    if not TIME_RE.fullmatch(schedule):
        raise ValueError("Enter a valid backup time.")
    frequency = raw.get("frequency", (old or {}).get("frequency", "daily"))
    if not isinstance(frequency, str) or frequency not in SCHEDULE_FREQUENCIES:
        raise ValueError("Choose daily, weekly or monthly backups.")
    try:
        weekday = int(raw.get("weekday", (old or {}).get("weekday", 0)))
        month_day = int(raw.get("month_day", (old or {}).get("month_day", 1)))
    except (ValueError, TypeError):
        raise ValueError("Invalid scheduled day.")
    if not 0 <= weekday <= 6 or not 1 <= month_day <= 31:
        raise ValueError("Choose a valid weekday or day of the month (1–31).")
    include_in_backup_all = raw.get("include_in_backup_all", (old or {}).get("include_in_backup_all", True))
    if type(include_in_backup_all) is not bool:
        raise ValueError("Include in Back up all must be on or off.")
    platform = raw.get("platform", (old or {}).get("platform", "raspberry-pi"))
    if platform not in ("raspberry-pi", "libreelec"):
        raise ValueError("Choose Raspberry Pi OS or LibreELEC.")
    if platform == "libreelec" and user != "root":
        raise ValueError("LibreELEC uses the root SSH account.")
    if old and platform != old.get("platform", "raspberry-pi"):
        raise ValueError("Device type cannot change. Add a new device to keep backup histories separate.")
    d = dict(old or {})
    d["platform"] = platform
    d["include_in_backup_all"] = include_in_backup_all
    destination = raw.get("destination", (old or {}).get("destination", "local"))
    if destination not in ("local", "nas", "both"):
        raise ValueError("Choose Mac storage, NAS, or both.")
    if destination in ("nas", "both"):
        url = nas_storage.canonical_url(raw.get("nas_url", (old or {}).get("nas_url", "")))
        history = list((old or {}).get("nas_history", []))
        previous_url = (old or {}).get("nas_url")
        if previous_url and previous_url not in history:
            history.append(previous_url)
        if url not in history:
            if len(history) >= 16:
                raise ValueError("Too many NAS destinations registered for this Pi.")
            history.append(url)
        d.update(nas_url=url, nas_history=history)
    if destination == "both":
        try:
            nas_keep = int(raw.get("nas_keep", (old or {}).get("nas_keep", keep)))
        except (ValueError, TypeError):
            raise ValueError("Invalid NAS retention.")
        if not 1 <= nas_keep <= 90:
            raise ValueError("NAS retention must be 1–90.")
        d["nas_keep"] = nas_keep
    d["destination"] = destination
    d.update(name=name, host=host, user=user, port=port, keep=keep,
             time=schedule, enabled=raw.get("enabled") is True, frequency=frequency,
             weekday=weekday, month_day=month_day)
    d.setdefault("id", uuid.uuid4().hex)
    d.setdefault("created", now())
    if old and any(d[k] != old[k] for k in ("host", "user", "port")):
        d.pop("info", None)
        d.pop("last_result", None)
    return d

class Manager:
    def __init__(self, state_dir=STATE_DIR, backup_dir=BACKUP_DIR, start=True):
        self.state_dir = Path(state_dir)
        self.backup_dir = Path(backup_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if sys.platform == "darwin" and self.backup_dir.parts[:2] == ("/", "Volumes"):
            parts = self.backup_dir.parts
            if len(parts) < 4 or not Path(*parts[:3]).is_mount():
                raise RuntimeError("External backup volume is not mounted; reconnect it first.")
        self.backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.config_path = self.state_dir / "devices.json"
        self.events_path = self.state_dir / "activity.json"
        self.preferences_path = self.state_dir / "backup-preferences.json"
        # Opt-in only, including existing installations upgrading from Beta 13.
        self.preferences = {"automatic_compaction":False}
        try:
            preferences = json.loads(self.preferences_path.read_text())
            if isinstance(preferences,dict) and preferences.get("automatic_compaction") is True:
                self.preferences["automatic_compaction"] = True
        except (OSError,ValueError):
            pass
        self.events = json.loads(self.events_path.read_text()) if self.events_path.exists() else []
        self.lock = threading.RLock()
        self.devices = json.loads(self.config_path.read_text()) if self.config_path.exists() else []
        if not isinstance(self.devices, list) or any(not ID_RE.fullmatch(d.get("id","")) for d in self.devices):
            raise ValueError("Invalid configuration. Review devices.json.")
        self.jobs = {}
        self.nas_reconnect = {}
        self.q = queue.Queue()
        self.restore = Restore(self)
        self.migrate_schedules()
        if start:
            # Both production entry points hold the exclusive instance lock.
            self.cleanup_interrupted_backups()
            self.cleanup_compact_workspace()
            threading.Thread(target=self.worker, daemon=True).start()
            threading.Thread(target=self.scheduler, daemon=True).start()

    def migrate_schedules(self):
        """Preserve earlier daily schedules and catch up once, not once per missed day."""
        current = local_now()
        changed = False
        for d in self.devices:
            if "frequency" not in d:
                d.update(frequency="daily", weekday=0, month_day=1)
                changed = True
            d.setdefault("weekday", 0)
            d.setdefault("month_day", 1)
            key = schedule_key(d)
            if d.get("schedule_key") == key and (not d.get("enabled") or due_datetime(d)):
                continue
            if not d.get("enabled"):
                set_due(d, None)
            elif "schedule_key" in d:
                # A legacy app may have edited the schedule after rollback.
                reset_schedule(d, current)
            else:
                # Old versions recorded scheduled_date at *queue* time, not completion.
                # Only a verified sidecar is evidence that a due backup was completed.
                latest_due = dt.datetime.combine(current.date(), dt.time.fromisoformat(d["time"]))
                if latest_due > current:
                    latest_due -= dt.timedelta(days=1)
                try:
                    created = local_datetime(d.get("created", ""))
                except (ValueError, TypeError):
                    created = latest_due
                latest = self.backups(d)
                completed = None
                if latest:
                    try:
                        completed = local_datetime(latest[0]["created"])
                    except (ValueError, TypeError, KeyError):
                        pass
                if latest_due < created or (completed and completed >= latest_due):
                    reset_schedule(d, current)
                else:
                    set_due(d, latest_due)
            changed = True
        if changed:
            self.save()

    def save(self):
        atomic_json(self.config_path, self.devices)

    def log(self, device, stage, message):
        with self.lock:
            event = {"at":now(),"device":device["name"],"stage":stage,"message":str(message)[:2000]}
            self.events = ([event]+self.events)[:300]
            try:
                atomic_json(self.events_path,self.events)
            except OSError as exc:
                print("Activity log write failed:", exc, file=sys.stderr,flush=True)

    def notify_failure(self, device, message):
        if sys.platform == "darwin":
            # No shell interpolation; notification availability depends on macOS settings.
            script = 'on run argv\n display notification (item 2 of argv) with title "Pi Vault backup failed" subtitle (item 1 of argv)\nend run'
            try:
                subprocess.Popen(["/usr/bin/osascript","-e",script,device["name"],str(message)[:200]],
                                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except OSError:
                pass

    def get(self, identity):
        for d in self.devices:
            if d["id"] == identity:
                return d
        raise ValueError("Device not found.")

    def check_storage(self):
        if sys.platform == "darwin" and self.backup_dir.parts[:2] == ("/", "Volumes"):
            if not Path(*self.backup_dir.parts[:3]).is_mount():
                raise RuntimeError("External backup volume disconnected.")
        if not self.backup_dir.is_dir():
            raise RuntimeError("Backup folder unavailable.")

    def folder(self, device):
        if not ID_RE.fullmatch(device["id"]):
            raise ValueError("Invalid device ID")
        return self.backup_dir / device["id"]

    def destination(self, device):
        return device.get("nas_url") if device.get("destination") == "nas" else "local"

    def locations(self, device):
        # Always scan Mac storage and every registered share, independent of write mode.
        urls = list(device.get("nas_history", []))
        if device.get("nas_url"):
            urls.append(device["nas_url"])
        return ["local", *dict.fromkeys(urls)]

    @contextlib.contextmanager
    def open_backup_folder(self, device, location, create=False):
        if location not in self.locations(device):
            raise ValueError("Unknown backup destination for this Pi.")
        if location == "local":
            self.check_storage()
            folder = self.folder(device)
            if create:
                folder.mkdir(mode=0o700, exist_ok=True)
            if folder.is_symlink() or folder.resolve().parent != self.backup_dir.resolve():
                raise RuntimeError("Backup folder is not trusted.")
            yield folder
        else:
            with nas_storage.ShareFolder(location, device["id"], create=create) as folder:
                yield folder

    def request_nas_connection(self, url, automatic=False):
        url = nas_storage.canonical_url(url)
        with self.lock:
            current = time.monotonic()
            if automatic and current - self.nas_reconnect.get(url, -600) < 300:
                return
            self.nas_reconnect[url] = current
        nas_storage.connect(url)

    def location_status(self, location):
        try:
            if location == "local":
                self.check_storage()
                root = self.backup_dir
            else:
                root = nas_storage.mount_root(location)
            disk = shutil.disk_usage(root)
            return {"location":location, "online":True, "free":disk.free,
                    "total":disk.total, "used":disk.used, "path":str(root)}
        except (OSError, RuntimeError, ValueError):
            return {"location":location, "online":False, "free":None,
                    "total":None, "used":None, "path":None}

    def destination_status(self, device):
        return self.location_status(self.destination(device))

    def folder_records(self, device, folder, location, report=None):
        found = []
        if location == "local":
            try:
                entries = list(folder.iterdir())
            except FileNotFoundError:
                return found
            # Explicit listing surfaces permission failures; Path.glob can suppress them.
            suffix = ".tar.gz" if device.get("platform") == "libreelec" else ".img.gz"
            sidecars = [p for p in entries if p.name.endswith(suffix+".json")]
            if report is not None:
                report["image_files"] = sum(p.name.endswith(suffix) for p in entries)
        else:
            suffix = ".tar.gz" if device.get("platform") == "libreelec" else ".img.gz"
            sidecars = folder.glob("*"+suffix+".json")
            if report is not None:
                report["image_files"] = len(folder.glob("*"+suffix))
        for p in sidecars:
            try:
                if p.is_symlink():
                    continue
                meta = json.loads(p.read_text())
                name = p.name[:-5]
                image = folder / name
                if (STAMP_RE.fullmatch(name) and meta["device_id"] == device["id"]
                    and (suffix != ".tar.gz" or meta.get("platform") == "libreelec")
                    and (suffix != ".img.gz" or meta.get("platform") != "libreelec")
                    and meta["file"] == name and meta["verified"] is True
                    and type(meta["raw_bytes"]) is int and meta["raw_bytes"] > 0
                    and type(meta["compressed_bytes"]) is int and meta["compressed_bytes"] > 0
                    and isinstance(meta["sha256_uncompressed"], str)
                    and re.fullmatch(r"[a-f0-9]{64}", meta["sha256_uncompressed"])
                    and image.is_file() and not image.is_symlink()
                    and image.stat().st_size == meta["compressed_bytes"]):
                    # Catalogue-only field for legacy dates and mixed-format sorting.
                    # Never rewrite older sidecars or image files.
                    found.append({**meta, "location": location, "path": str((folder if location == "local" else folder.path) / name),
                                  "started_at": backup_file_time(name).isoformat(timespec="microseconds")})
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(found, key=lambda m: (m["started_at"], m["file"]), reverse=True)

    def catalogue(self, device, location=None):
        found, reports = [], []
        for where in [location] if location is not None else self.locations(device):
            report = {"location":where, "status":"available", "verified":0, "image_files":0}
            try:
                with self.open_backup_folder(device, where) as folder:
                    rows = self.folder_records(device, folder, where, report)
                    found.extend(rows)
                    report["verified"] = len(rows)
            except FileNotFoundError:
                # A mounted share without this device's folder is simply empty.
                status = self.location_status(where)
                report["status"] = "available" if status["online"] else "unavailable"
            except (OSError, RuntimeError, ValueError) as exc:
                report.update(status="unavailable", error=str(exc))
            reports.append(report)
        return sorted(found, key=lambda m: (m["started_at"], m["file"], m["location"]), reverse=True), reports

    def backups(self, device, location=None):
        return self.catalogue(device, location)[0]

    def pending_copies(self, device, rows=None):
        rows = self.backups(device, "local") if rows is None else rows
        return [b for b in rows if b.get("location") == "local"
                and b.get("replicate_to") in self.locations(device)[1:]
                and b.get("replication_complete") is not True]

    def source_path(self, device, meta):
        location = meta.get("location", "local")
        if not STAMP_RE.fullmatch(meta["file"]):
            raise ValueError("Invalid backup filename.")
        with self.open_backup_folder(device, location) as folder:
            image = folder / meta["file"]
            if image.is_symlink() or not image.is_file():
                raise ValueError("Backup no longer available.")
            return (folder if location == "local" else folder.path) / meta["file"]

    def set_backup_preferences(self, raw):
        if set(raw) != {"automatic_compaction"} or type(raw["automatic_compaction"]) is not bool:
            raise ValueError("Automatic backup compaction must be on or off.")
        with self.lock:
            preferences = {"automatic_compaction":raw["automatic_compaction"]}
            atomic_json(self.preferences_path, preferences)
            self.preferences = preferences
            return dict(preferences)

    def snapshot(self):
        with self.lock:
            devices = []
            locations = {where:self.location_status(where) for where in
                         dict.fromkeys(["local", *(where for d in self.devices for where in self.locations(d))])}
            for d in self.devices:
                backups, catalogue = self.catalogue(d)
                j = self.jobs.get(d["id"])
                devices.append({**d, "include_in_backup_all": d.get("include_in_backup_all", True), "schedule": schedule_status(d, local_now()), "backups": backups, "folder": str(self.folder(d)), "destination_status": locations[self.destination(d)], "catalogue":catalogue,
                                "nas_status":locations.get(d.get("nas_url")), "pending_copies":len(self.pending_copies(d, backups)),
                                "job": {k:v for k,v in j.items() if k != "stop"} if j else None})
            unknown = 0
            try:
                self.check_storage()
                disk = shutil.disk_usage(self.backup_dir)
                total, free = disk.total, disk.free
                registered = {d["id"] for d in self.devices}
                unknown = sum(ID_RE.fullmatch(p.name) is not None and p.name not in registered
                              and not p.is_symlink() and p.is_dir() for p in self.backup_dir.iterdir())
            except (OSError, RuntimeError):
                total = free = 0
            return {"devices": devices, "backup_preferences":dict(self.preferences), "events":self.events[:50], "restore":self.restore.status(), "storage": {"path": str(self.backup_dir),
                    "total": total, "free": free, "locations":list(locations.values()), "unregistered_mac_folders":unknown,
                    "backup_bytes": sum(b["compressed_bytes"] for d in devices for b in d["backups"])}}

    def upsert(self, raw):
        with self.lock:
            identity = raw.get("id")
            old = self.get(identity) if identity else None
            if old and self.is_active(identity):
                raise ValueError("Cancel or wait for the active job before editing.")
            d = validate_device(raw, old)
            if old and (old.get("nas_history") or self.backups(old)) and any(d[k] != old[k] for k in ("host","user","port")):
                raise ValueError("Connection details cannot change once images exist. Add a new Pi to preserve separate backup histories.")
            if any(x["id"] != d["id"] and (x["host"],x["user"],x["port"]) == (d["host"],d["user"],d["port"]) for x in self.devices):
                raise ValueError("This SSH connection is already registered.")
            if not old or schedule_key(old) != schedule_key(d) or (d["enabled"] and not due_datetime(d)):
                reset_schedule(d, local_now())
            if old:
                self.devices[self.devices.index(old)] = d
            else:
                self.devices.append(d)
            self.save()
            return d

    def is_active(self, identity):
        return self.jobs.get(identity, {}).get("stage") in ACTIVE

    def enqueue(self, identity, kind, automatic=False):
        with self.lock:
            self.get(identity)
            if self.restore.busy():
                raise ValueError("Finish or cancel the restore before starting another job.")
            if self.is_active(identity):
                raise ValueError("This Pi already has a job queued or running.")
            self.jobs[identity] = {"stage":"Queued", "kind":kind, "done":0, "total":0,
                                   "speed":0, "automatic":automatic, "cancel_requested":False,
                    "message":"Waiting for the backup queue", "stop":threading.Event()}
            self.q.put(identity)
            self.log(self.get(identity),"Queued",("NAS copy" if kind == "replicate" else "Scheduled backup" if automatic else kind.capitalize())+" queued")

    def backup_all(self):
        """Queue only opted-in, idle Pis; individual and scheduled jobs are independent."""
        with self.lock:
            if self.restore.busy():
                raise ValueError("Finish or cancel the restore before starting another job.")
            eligible = [d["id"] for d in self.devices
                        if d.get("include_in_backup_all", True) and not self.is_active(d["id"])]
            for identity in eligible:
                self.enqueue(identity, "backup")
            return len(eligible)

    def power_action(self, raw):
        if set(raw)!={"id","action","confirm"} or raw["action"] not in ("reboot","shutdown"):
            raise ValueError("Invalid power request")
        with self.lock:
            d=self.get(raw["id"])
            if d.get("platform") == "libreelec":
                raise ValueError("Power controls are not enabled for LibreELEC.")
            if raw["confirm"]!=raw["action"].upper()+" "+d["id"]:
                raise ValueError("Confirm the selected Pi and action")
            if self.restore.busy() or any(self.is_active(item["id"]) for item in self.devices):
                raise ValueError("Wait until all backup, restore and other jobs finish before using power controls")
            self.enqueue(d["id"],raw["action"])

    def action(self, identity, kind):
        with self.lock:
            d = self.get(identity)
            if kind == "cancel":
                if not self.is_active(identity):
                    raise ValueError("This job has already finished.")
                job = self.jobs[identity]
                if job["kind"] in {"reboot","shutdown"}:
                    raise ValueError("A power request cannot be cancelled or retried automatically.")
                if job["stage"] == "Finishing":
                    raise ValueError("The verified image is being saved. Let this final step finish.")
                job["stop"].set()
                job["cancel_requested"] = True
                job["message"] = "Stopping safely; waiting for current I/O and deleting incomplete data."
                return
            if kind == "remove":
                if self.is_active(identity):
                    raise ValueError("Cancel or wait for the active job first.")
                self.devices.remove(d)
                self.jobs.pop(identity,None)
                self.save()
                return
            if kind not in ("backup", "test"):
                raise ValueError("Unknown action")
            self.enqueue(identity,kind)

    def update(self, identity, stage, done=0, total=0, speed=0, message=""):
        with self.lock:
            job = self.jobs[identity]
            if job["stop"].is_set() and stage in ACTIVE:
                message = "Stopping safely; waiting for current I/O and deleting incomplete data."
            job.update(stage=stage, done=done, total=total, speed=speed, message=message)

    def cleanup_folder(self, device, folder):
        """Remove only app-owned incomplete images, with destination pinned."""
        try:
            suffix = ".tar.gz" if device.get("platform") == "libreelec" else ".img.gz"
            for partial in folder.glob("*"+suffix+".partial"):
                try:
                    name = partial.name[:-len(".partial")]
                    backup_file_time(name)
                    if partial.is_symlink() or not partial.is_file():
                        continue
                    if (folder / name).exists() or (folder / (name + ".json")).exists():
                        continue
                    if isinstance(folder, Path):
                        self.check_storage()
                    partial.unlink()
                    self.log(device, "Interrupted", "Removed incomplete backup: " + partial.name)
                except (OSError, RuntimeError) as exc:
                    self.log(device, "Cleanup warning", str(exc))
                except ValueError:
                    continue
        except (OSError, RuntimeError) as exc:
            self.log(device, "Cleanup warning", str(exc))

    def cleanup_interrupted_backups(self):
        for device in self.devices:
            for location in self.locations(device):
                try:
                    with self.open_backup_folder(device, location) as folder:
                        if isinstance(folder, Path) and not folder.is_dir():
                            continue
                        self.cleanup_folder(device, folder)
                except (OSError, RuntimeError, ValueError):
                    continue

    def cleanup_compact_workspace(self):
        # Called only by the instance-lock holder before backup jobs start.
        # Remove private compaction scratch directories, never backups.
        for path in self.state_dir.glob("compact-*"):
            try:
                if (re.fullmatch(r"compact-[a-zA-Z0-9_]{8}",path.name)
                        and not path.is_symlink() and path.is_dir()
                        and path.stat().st_uid == os.getuid()):
                    shutil.rmtree(path)
            except OSError:
                continue

    def prune(self, device, folder=None, location=None):
        """Retention applies only to the destination of the successful backup."""
        location = self.destination(device) if location is None else location
        if folder is None:
            try:
                with self.open_backup_folder(device, location) as opened:
                    return self.prune(device, opened, location)
            except (OSError, RuntimeError, ValueError) as exc:
                return [str(exc)]
        warnings = []
        keep = device.get("nas_keep", device["keep"]) if location != "local" and device.get("destination") == "both" else device["keep"]
        for meta in self.folder_records(device, folder, location)[keep:]:
            # Never discard the only verified copy while NAS replication is pending.
            if location == "local" and meta.get("replicate_to") and meta.get("replication_complete") is not True:
                continue
            path = folder / meta["file"]
            try:
                if isinstance(folder, Path):
                    self.check_storage()
                path.unlink()
                path.with_name(path.name+".json").unlink()
            except (OSError, RuntimeError) as exc:
                warnings.append(str(exc))
        return warnings

    def worker(self):
        while True:
            identity = self.q.get()
            try:
                self.run_job(identity)
            except Exception as exc:
                print("Job bookkeeping failed:", exc, file=sys.stderr, flush=True)
                with self.lock:
                    if identity in self.jobs:
                        self.update(identity, "Failed", message=str(exc))
            finally:
                self.q.task_done()

    def compact_backup(self, device, tmp, folder, total, digest, stop, update):
        """Use a verified raw image to make a smaller verified derivative.

        Preserve the raw partial until the derivative is independently verified
        on the chosen destination. No on-Pi changes, no silent NAS fallback.
        """
        from shrink import prepare_image, tools_available
        if not tools_available() or total < GIB or total % 512:
            return total, digest, {"compacted":False,"compaction_note":"Full verified image retained; compaction unavailable or unsafe."}
        reduction=min(GIB,total//20)
        target=((total-reduction)//512)*512
        if target <= 0 or target >= total:
            return total,digest,{}
        def check():
            if stop.is_set(): raise Cancelled("Backup cancelled")
            if free_space(self.state_dir)<MIN_FREE:
                raise RuntimeError("Not enough local working space for compaction.")
        def emit(event):
            check()
            update("Compacting",event.get("done",0),event.get("total",0),event.get("speed",0))
        candidate=None
        try:
            check()
            # Uncompressed workspace stays on the Mac; the NAS remains the
            # selected destination. A collision never overwrites an image.
            with tempfile.TemporaryDirectory(prefix="compact-",dir=self.state_dir) as work:
                source=tmp if isinstance(tmp,Path) else folder.path/tmp.name
                req={"image":str(source),"bytes":total,"compressed":tmp.stat().st_size,
                     "sha256":digest,"disk":{"size":target,"block":512}}
                fitted=prepare_image(req,work,emit,check=check,pinned_source=tmp)
                if fitted["bytes"] >= total:
                    raise ValueError("Compaction did not reduce the image.")
                if free_space(folder)<fitted["compressed"]+MIN_FREE:
                    raise RuntimeError("Not enough space for verified compact copy.")
                name=backup_filename(device["name"])
                candidate=folder/(name+".partial")
                if any(x.exists() or x.is_symlink() for x in
                       (candidate,folder/name,folder/(name+".json"))):
                    candidate=None
                    raise RuntimeError("Compaction filename collision.")
                with Path(fitted["image"]).open("rb") as source_file,candidate.open("xb") as out:
                    while True:
                        check()
                        if free_space(folder)<MIN_FREE:
                            raise RuntimeError("Not enough destination space for compaction.")
                        data=source_file.read(BUFFER)
                        if not data: break
                        out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
                if candidate.stat().st_size!=fitted["compressed"]:
                    raise ValueError("Compact copy size mismatch.")
                update("Verifying compact backup",0,fitted["bytes"])
                verify_image(candidate,fitted["bytes"],fitted["sha256"],
                             lambda stage,done,total,speed:update("Verifying compact backup",done,total,speed),stop)
            check()
            if isinstance(folder,Path):self.check_storage()
            candidate.replace(tmp)
            candidate=None
            return fitted["bytes"],fitted["sha256"],{"compacted":True,"original_raw_bytes":total,"original_sha256_uncompressed":digest}
        except Cancelled: raise
        except Exception as exc:
            if stop.is_set(): raise Cancelled("Backup cancelled") from exc
            # The original verified partial was not modified.
            self.log(device,"Compaction skipped",str(exc))
            return total,digest,{"compacted":False,"compaction_note":"Full verified image retained; compaction unavailable or unsafe."}
        finally:
            if candidate is not None:
                try:
                    if isinstance(folder,Path):self.check_storage()
                    candidate.unlink(missing_ok=True)
                except (OSError,RuntimeError) as exc:
                    self.log(device,"Cleanup warning",str(exc))

    def run_job(self, identity):
        with self.lock:
            device = dict(self.get(identity))
            job = self.jobs[identity]
            kind, stop = job["kind"], job["stop"]
            automatic_compaction = self.preferences["automatic_compaction"]
            archive = device.get("platform") == "libreelec"
        tmp = None
        caf = None
        storage = contextlib.ExitStack()
        location = self.destination(device)
        update = lambda stage, done=0, total=0, speed=0: self.update(identity, stage, done,total,speed)
        try:
            if stop.is_set():
                raise Cancelled("Job cancelled")
            if kind in {"reboot","shutdown"}:
                self.run_power_job(device,kind,update)
                return
            if kind == "replicate":
                if sys.platform == "darwin":
                    caf = subprocess.Popen(["/usr/bin/caffeinate","-i","-m","-w",str(os.getpid())],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                self.replicate_job(device, stop, update)
                return
            self.update(identity,"Connecting",message="Checking SSH access and disk size")
            info = remote_info(device, stop)
            if stop.is_set():
                raise Cancelled("Job cancelled")
            with self.lock:
                self.get(identity)["info"] = info
                self.save()
            if kind == "test":
                with self.lock:
                    if stop.is_set():
                        raise Cancelled("Connection cancelled")
                    self.log(device,"Complete",f"Connection test passed · {info['disk']}")
                    self.update(identity, "Complete",message="Connected · LibreELEC settings ready" if archive else f"Connected · {info['disk']} · {info['bytes']:,} bytes")
                return
            try:
                folder = storage.enter_context(self.open_backup_folder(device, location, create=True))
            except (OSError, RuntimeError) as exc:
                if location != "local":
                    # Finder reconnects with saved Keychain credentials if available.
                    # Never create a substitute directory or fall back to the Mac.
                    with contextlib.suppress(OSError, RuntimeError, ValueError):
                        self.request_nas_connection(location, automatic=True)
                    raise RuntimeError("NAS destination unavailable; reconnect in Finder and retry: " + str(exc)) from exc
                raise
            if free_space(folder) < MIN_FREE * 2:
                raise RuntimeError("Not enough free space on the selected destination (at least 2 GiB required)")
            # Clean up a previously interrupted NAS job after a successful reconnect.
            if location != "local":
                self.cleanup_folder(device, folder)
            path = folder / backup_filename(device["name"], archive=True) if archive else folder / backup_filename(device["name"])
            # Refuse even a very unlikely collision, including an orphaned sidecar.
            if any(candidate.exists() or candidate.is_symlink() for candidate in
                   (path, path.with_name(path.name+".json"), path.with_name(path.name+".partial"))):
                raise RuntimeError("Backup filename already exists; retry to generate a new name.")
            tmp = path.with_name(path.name+".partial")
            if sys.platform == "darwin":
                caf = subprocess.Popen(["/usr/bin/caffeinate","-i","-m","-w",str(os.getpid())],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            update("Imaging",0,info["bytes"])
            result = read_image(device,tmp,info["bytes"],update,stop,folder)
            digest, received = result if archive else (result, info["bytes"])
            update("Verifying",0,received)
            verify_image(tmp, received,digest,update,stop)
            if archive:
                verify_settings_archive(tmp,stop)
            raw_bytes,compact_meta=received,{}
            if automatic_compaction and device.get("platform") != "libreelec":
                raw_bytes,digest,compact_meta=self.compact_backup(device,tmp,folder,raw_bytes,digest,stop,update)
            # Atomically cross the cancellation boundary. Once Finishing begins,
            # the verified image must be committed and retention may run.
            with self.lock:
                if stop.is_set():
                    raise Cancelled("Backup cancelled")
                self.update(identity,"Finishing",received,received,message="Saving verified image and applying retention")
            meta = {"file":path.name, "device_id":identity, "device_name":device["name"], "created":now(),
                    "disk":info["disk"], "platform":device.get("platform", "raspberry-pi"), "raw_bytes":raw_bytes, "compressed_bytes":tmp.stat().st_size,
                    "sha256_uncompressed":digest, "verified":True, "method":"live LibreELEC settings archive" if archive else "non-atomic live disk image"}
            meta.update(compact_meta)
            if compact_meta.get("compacted"):
                meta["method"]="verified compacted live disk image"
            if device.get("destination") == "both":
                meta.update(replicate_to=device["nas_url"], replication_complete=False,
                            replica_keep=device.get("nas_keep", device["keep"]))
            # A crash between these writes leaves an unlisted image, never an assumed success.
            tmp.replace(path)
            tmp = None
            atomic_json(path.with_name(path.name+".json"),meta)
            warnings = self.prune(device, folder, location)
            msg = "LibreELEC settings archive saved and SHA-256 verified." if archive else "Image saved and SHA-256 verified."
            if compact_meta.get("compacted"):
                msg = f"Compact image saved and SHA-256 verified; requires {raw_bytes:,} bytes."
            elif compact_meta.get("compaction_note"):
                msg += " "+compact_meta["compaction_note"]
            if device.get("destination") == "both":
                msg += " NAS copy pending; it will run automatically."
            if warnings:
                msg += " Retention warning: "+"; ".join(warnings)
            with self.lock:
                saved = self.get(identity)
                saved["last_result"] = {"stage":"Complete","at":now(),"message":msg}
                self.finish_schedule(saved, "Complete", local_now())
                self.save()
                self.update(identity,"Complete",received,received,message=msg)
                self.log(device,"Complete",msg)
        except Exception as e:
            cancelled = isinstance(e, Cancelled) or (stop.is_set() and job["stage"] != "Finishing")
            stage = "Cancelled" if cancelled else "Failed"
            message = "Backup cancelled" if cancelled and kind == "backup" else "Job cancelled" if cancelled else str(e)
            # Finish cleanup before marking the job inactive, so the service cannot
            # shut down or start another job while partial deletion is pending.
            if tmp:
                try:
                    if location == "local":
                        self.check_storage()
                    tmp.unlink(missing_ok=True)
                except (OSError, RuntimeError) as exc:
                    message += "; incomplete file cleanup deferred: " + str(exc)
                    self.log(device, "Cleanup warning", message)
                tmp = None
            repeated_retry = False
            with self.lock:
                if kind == "replicate":
                    saved = self.get(identity)
                    saved["replication_retry_at"] = time.time() + RETRY_SECONDS
                    self.save()
                    message = "Mac backup retained; NAS copy will retry. " + message
                if kind == "backup":
                    saved = self.get(identity)
                    repeated_retry = bool(job.get("automatic") and saved.get("schedule_retry_at"))
                    saved["last_result"] = {"stage":stage,"at":now(),"message":message,
                                            "result_id":uuid.uuid4().hex}
                    self.finish_schedule(saved, stage, local_now())
                    self.save()
                self.update(identity,stage,message=message)
                self.log(device,stage,message)
            if kind == "backup" and stage == "Failed" and not repeated_retry:
                self.notify_failure(device,str(e))
        finally:
            if tmp:
                try:
                    if location == "local":
                        self.check_storage()
                    tmp.unlink(missing_ok=True)
                except (OSError, RuntimeError) as exc:
                    self.log(device, "Cleanup warning", "Could not remove incomplete backup: " + str(exc))
            storage.close()
            if caf:
                caf.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    caf.wait(timeout=5)

    def run_power_job(self, device, kind, update):
        update("Power command")
        try:
            before=power_boot_id(device)
        except (OSError,ValueError,RuntimeError) as exc:
            raise RuntimeError("Power controls unavailable. Run Devices → Connect a Raspberry Pi again and enable power controls, or check SSH: "+str(exc)) from exc
        # The Pi's root helper shares the imaging lock and refuses competing jobs.
        # An interrupted SSH connection is ambiguous: never resend a power command.
        try:
            ack=power_exchange(device,kind)
        except (OSError,ValueError,RuntimeError) as exc:
            raise RuntimeError("Power request not confirmed; check the Pi before retrying. "+str(exc)) from exc
        if ack!="PIVAULT_POWER_ACCEPTED":
            raise RuntimeError("Power request not confirmed; check the Pi before retrying.")
        if kind=="shutdown":
            message="Shutdown accepted. The Pi may now be offline; restore power manually to restart it."
        else:
            self.update(device["id"],"Waiting for reboot",message="Reboot accepted; checking for a new boot ID.")
            deadline=time.monotonic()+180
            message=None
            while time.monotonic()<deadline:
                time.sleep(5)
                try:
                    if power_boot_id(device)!=before:
                        message="Reboot verified: Pi is back online."
                        break
                except (OSError,ValueError,RuntimeError):
                    pass
            if message is None:
                raise RuntimeError("Reboot accepted, but the Pi did not return within the check window. Check its power and network; no command was repeated.")
        with self.lock:
            self.update(device["id"],"Complete",message=message)
            self.log(device,"Complete",message)

    def replicate_job(self, device, stop, update):
        """Copy an already verified local image, without contacting the Raspberry Pi."""
        identity = device["id"]
        pending = self.pending_copies(device)
        if not pending:
            self.update(identity, "Complete", message="No pending NAS copies.")
            return
        meta = pending[-1]  # oldest first, to relieve local retention pressure
        location = meta["replicate_to"]
        source = self.source_path(device, meta)
        tmp = None
        try:
            with self.open_backup_folder(device, location, create=True) as folder:
                self.cleanup_folder(device, folder)
                target = folder / meta["file"]
                sidecar = target.with_name(target.name + ".json")
                original = {k:v for k,v in meta.items() if k not in
                            ("location","path","started_at","replicate_to","replication_complete","replica_keep")}
                if target.exists() or sidecar.exists():
                    # Retry after an interruption during commit, but never overwrite an unrelated file.
                    if target.is_symlink() or not target.is_file() or target.stat().st_size != meta["compressed_bytes"]:
                        raise RuntimeError("Existing NAS image conflicts with the pending copy.")
                    if sidecar.exists() and (sidecar.is_symlink() or json.loads(sidecar.read_text()) != original):
                        raise RuntimeError("Existing NAS sidecar conflicts with the pending copy.")
                    update("Verifying NAS",0,meta["raw_bytes"])
                    verify_image(target, meta["raw_bytes"], meta["sha256_uncompressed"],
                                 lambda stage,*args:update("Verifying NAS",*args), stop)
                else:
                    if free_space(folder) < meta["compressed_bytes"] + MIN_FREE:
                        raise RuntimeError("Not enough available NAS space for the verified image.")
                    tmp = target.with_name(target.name + ".partial")
                    start, count = time.monotonic(), 0
                    try:
                        with source.open("rb") as src, tmp.open("xb") as dst:
                            while True:
                                if stop.is_set():
                                    raise Cancelled("NAS copy cancelled")
                                chunk = src.read(BUFFER)
                                if not chunk:
                                    break
                                if free_space(folder) < MIN_FREE:
                                    raise RuntimeError("NAS storage is full.")
                                dst.write(chunk)
                                count += len(chunk)
                                update("Copying to NAS",count,meta["compressed_bytes"],count/max(.01,time.monotonic()-start))
                            dst.flush()
                            os.fsync(dst.fileno())
                        if count != meta["compressed_bytes"]:
                            raise RuntimeError("Local image size changed.")
                        update("Verifying NAS",0,meta["raw_bytes"])
                        verify_image(tmp, meta["raw_bytes"], meta["sha256_uncompressed"],
                                     lambda stage,*args:update("Verifying NAS",*args), stop)
                        with self.lock:
                            if stop.is_set():
                                raise Cancelled("NAS copy cancelled")
                            self.update(identity,"Finishing",message="Saving verified NAS copy")
                        if target.exists() or sidecar.exists():
                            raise RuntimeError("NAS backup filename already exists.")
                        tmp.replace(target)
                        tmp = None
                    finally:
                        if tmp is not None:
                            with contextlib.suppress(OSError, RuntimeError):
                                tmp.unlink(missing_ok=True)
                with self.lock:
                    if stop.is_set():
                        raise Cancelled("NAS copy cancelled")
                    self.update(identity,"Finishing",message="Saving verified NAS copy")
                if not sidecar.exists():
                    atomic_json(sidecar,original)
                # The durable local marker remains pending until verified NAS metadata is committed.
                local_sidecar = source.with_name(source.name+".json")
                local_meta = json.loads(local_sidecar.read_text())
                local_meta["replication_complete"] = True
                self.check_storage()
                atomic_json(local_sidecar,local_meta)
                retention_device = {**device,"destination":"both","nas_keep":
                                    (device.get("nas_keep",device["keep"]) if device.get("destination")=="both" else device["keep"])
                                    if device.get("nas_url")==location else meta.get("replica_keep",device["keep"])}
                warnings = self.prune(retention_device,folder,location)
                warnings += self.prune(device,location="local")
            with self.lock:
                saved = self.get(identity)
                saved.pop("replication_retry_at",None)
                self.save()
                message = "Mac and NAS copies verified."
                if warnings:
                    message += " Retention warning: " + "; ".join(warnings)
                self.update(identity,"Complete",message=message)
                self.log(device,"Complete",message)
        except (OSError, RuntimeError):
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                if not self.location_status(location)["online"]:
                    self.request_nas_connection(location,automatic=True)
            raise

    def finish_schedule(self, d, stage, current):
        """Only a verified completion covers the due run; retry failures.
        An explicit cancellation skips the due occurrence, not all future runs."""
        due = due_datetime(d)
        if not d.get("enabled") or not due or due > current:
            return
        if stage in ("Complete", "Cancelled"):
            set_due(d, next_occurrence(d, current))
            if stage == "Complete":
                # Keep the old daily marker useful if the user rolls back.
                d["scheduled_date"] = current.date().isoformat()
        elif stage == "Failed":
            d["schedule_retry_at"] = current.timestamp() + RETRY_SECONDS

    def scheduler_tick(self, current=None):
        current = (current or local_now()).replace(tzinfo=None)
        with self.lock:
            if self.restore.busy() or any(self.is_active(d["id"]) and self.jobs[d["id"]]["kind"] in {"reboot","shutdown"} for d in self.devices):
                return
            for d in self.devices:
                if self.is_active(d["id"]):
                    continue
                if current.timestamp() >= d.get("replication_retry_at",0) and self.pending_copies(d):
                    self.enqueue(d["id"], "replicate", automatic=True)
                    continue
                if not d["enabled"]:
                    continue
                due = due_datetime(d)
                if not due or current < due or current.timestamp() < d.get("schedule_retry_at", 0):
                    continue
                # A crash after a verified sidecar was written but before schedule
                # bookkeeping must not create another full image on restart.
                latest = self.backups(d, self.destination(d))
                if latest:
                    try:
                        completed = local_datetime(latest[0]["created"])
                    except (ValueError, TypeError, KeyError):
                        completed = None
                    if completed and due <= completed <= current:
                        set_due(d, next_occurrence(d, completed))
                        self.save()
                        due = due_datetime(d)
                        if due > current:
                            continue
                self.enqueue(d["id"], "backup", automatic=True)

    def scheduler(self):
        while True:
            try:
                self.scheduler_tick()
            except Exception as e:
                print("Scheduler:", e, file=sys.stderr,flush=True)
            time.sleep(20)

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "PiVault"
    def log_message(self,*args):
        pass

    def trusted(self):
        return self.headers.get("Host") in {f"127.0.0.1:{self.server.server_port}",f"localhost:{self.server.server_port}"}

    def respond(self, status, body, content_type="application/json"):
        if content_type == "application/json":
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.trusted():
            self.respond(403,{"error":"Invalid host"}); return
        if self.path == "/api/state":
            self.respond(200,{"token":self.server.token,**self.server.manager.snapshot()}); return
        files = {"/":("index.html","text/html; charset=utf-8"),"/styles.css":("styles.css","text/css; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8")}
        if self.path in files:
            path,mime=files[self.path]
            self.respond(200,(BASE/path).read_bytes(),mime); return
        self.respond(404,{"error":"Not found"})

    def do_POST(self):
        origin = self.headers.get("Origin")
        if (not self.trusted() or origin != "http://"+self.headers.get("Host","")
            or not secrets.compare_digest(self.headers.get("X-Pi-Vault-Token",""),self.server.token)):
            self.respond(403,{"error":"Request blocked"}); return
        try:
            n = int(self.headers.get("Content-Length","0"))
            if not 0 < n <= 16384 or self.headers.get_content_type() != "application/json":
                raise ValueError("Invalid request")
            raw = json.loads(self.rfile.read(n))
            if not isinstance(raw,dict):
                raise ValueError("Invalid request")
            if self.path == "/api/device":
                self.server.manager.upsert(raw)
            elif self.path == "/api/backup-preferences":
                self.respond(200,{"backup_preferences":self.server.manager.set_backup_preferences(raw)}); return
            elif self.path == "/api/nas/connect":
                self.server.manager.request_nas_connection(raw.get("url"))
            elif self.path == "/api/backup-all":
                self.respond(200, {"ok": True, "queued": self.server.manager.backup_all()}); return
            elif self.path == "/api/power":
                self.server.manager.power_action(raw)
            elif self.path == "/api/action":
                self.server.manager.action(raw.get("id"),raw.get("action"))
            elif self.path == "/api/restore/disks":
                self.respond(200,{"disks":self.server.manager.restore.disks()}); return
            elif self.path == "/api/restore/prepare":
                self.respond(200,self.server.manager.restore.prepare(raw)); return
            elif self.path == "/api/restore/cancel":
                self.server.manager.restore.cancel()
            else:
                self.respond(404,{"error":"Not found"}); return
            self.respond(200,{"ok":True})
        except (ValueError, TypeError, KeyError) as e:
            self.respond(400,{"error":str(e)})
        except Exception as e:
            self.respond(500,{"error":str(e)})

def agent_plist():
    return Path.home()/"Library/LaunchAgents/com.local.pivault.plist"

def install_agent():
    if sys.platform != "darwin":
        raise RuntimeError("LaunchAgent is only available on macOS.")
    path = agent_plist()
    path.parent.mkdir(exist_ok=True,parents=True)
    STATE_DIR.mkdir(exist_ok=True,parents=True)
    label = "com.local.pivault"
    with (STATE_DIR/"instance.lock").open("a") as probe:
        try:
            fcntl.flock(probe,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Pi Vault is running. Finish all jobs and stop it before installing the service.")
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl","bootout",domain,str(path)],capture_output=True)
    with path.open("wb") as f:
        plistlib.dump({"Label":label,"ProgramArguments":[sys.executable,str(BASE/"app.py")],
          "RunAtLoad":True,"KeepAlive":True,"ThrottleInterval":30,
          "EnvironmentVariables":{"PIVAULT_STATE_DIR":str(STATE_DIR),"PIVAULT_BACKUP_DIR":str(BACKUP_DIR)},
          "StandardOutPath":str(STATE_DIR/"service.log"),"StandardErrorPath":str(STATE_DIR/"service.log")},f)
    subprocess.run(["launchctl","bootstrap",domain,str(path)],check=True)
    print("Background service installed. Open http://127.0.0.1:8765")

def uninstall_agent():
    path = agent_plist()
    subprocess.run(["launchctl","bootout",f"gui/{os.getuid()}",str(path)],capture_output=True)
    path.unlink(missing_ok=True)
    print("Background service removed. Backups and settings were kept.")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--open",action="store_true")
    parser.add_argument("--install-agent",action="store_true")
    parser.add_argument("--uninstall-agent",action="store_true")
    args=parser.parse_args()
    os.umask(0o077)
    if args.install_agent:
        install_agent(); return
    if args.uninstall_agent:
        uninstall_agent(); return
    STATE_DIR.mkdir(exist_ok=True,parents=True)
    lockfile = (STATE_DIR/"instance.lock").open("a")
    try:
        fcntl.flock(lockfile,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        if args.open:
            webbrowser.open(f"http://127.0.0.1:{PORT}")
        print("Pi Vault is already running.")
        return
    server=http.server.ThreadingHTTPServer(("127.0.0.1",PORT),Handler)
    server.manager=Manager()
    server.token=secrets.token_hex(32)
    print(f"Pi Vault running at http://127.0.0.1:{PORT}",flush=True)
    if args.open:
        webbrowser.open(f"http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping Pi Vault. Any active backup will be incomplete.",flush=True)
    finally:
        server.server_close()

if __name__ == "__main__":
    main()
