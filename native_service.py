"""User-level launchd service. No privileged installation, no network updater."""
import argparse
import json
import os
import plistlib
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import app
from native_backend import VERSION

LABEL = "com.knobby888.pivault.native"
DOMAIN = f"gui/{os.getuid()}"
TARGET = DOMAIN + "/" + LABEL
STATE = app.STATE_DIR
RUNTIME = STATE / "native-agent.plist"
LOGIN = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
BASE = app.BASE
URL = "http://127.0.0.1:8765"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}),
    # Never send dashboard data or its token to a redirected URL.
    type("NoRedirect", (urllib.request.HTTPRedirectHandler,), {
        "redirect_request": lambda self, req, fp, code, msg, headers, newurl: None
    })())


def api(path, token=None):
    headers = {}
    data = None
    if token is not None:
        headers = {"Origin": URL, "X-Pi-Vault-Token": token,
                   "Content-Type": "application/json"}
        data = b"{}"
    with OPENER.open(urllib.request.Request(URL + path, data=data, headers=headers), timeout=2) as r:
        return json.load(r)


def ping():
    try:
        return api("/api/native/ping")
    except (OSError, ValueError):
        return None


def ours():
    p = ping()
    if not isinstance(p, dict):
        return False
    if p.get("version") != VERSION or p.get("install") != str(BASE):
        raise RuntimeError("A different Pi Vault native installation is running. Stop it before switching.")
    return not p.get("stopping")


def launchctl(*args, check=True):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, check=check)


def loaded():
    return launchctl("print", TARGET, check=False).returncode == 0


def definition():
    env = {"PIVAULT_STATE_DIR": str(STATE), "PIVAULT_BACKUP_DIR": str(app.BACKUP_DIR),
           "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONDONTWRITEBYTECODE": "1"}
    return {"Label": LABEL, "ProgramArguments": [sys.executable, str(BASE / "native_backend.py")],
            "RunAtLoad": True, "KeepAlive": False,
            "WorkingDirectory": str(BASE), "EnvironmentVariables": env,
            "StandardOutPath": str(STATE / "native-service.log"),
            "StandardErrorPath": str(STATE / "native-service.log")}


def write_plist(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    # State contains the user's private settings; never use public temp files.
    with temp.open("wb") as f:
        plistlib.dump(data, f)
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def start():
    if ours():
        return
    if loaded():
        # Never force-restart a service: it may be restoring a card.
        launchctl("kickstart", TARGET, check=False)
    else:
        write_plist(RUNTIME, definition())
        launchctl("bootstrap", DOMAIN, str(RUNTIME))
    for _ in range(60):
        if ours():
            return
        time.sleep(0.25)
    raise RuntimeError("Pi Vault could not start. Stop the old v1.2.1 Terminal/background service first, or inspect native-service.log in Application Support/Pi Vault.")


def stop():
    if not ours():
        if loaded():
            raise RuntimeError("Service status unavailable. Do not force-stop it during a possible restore.")
        return
    state = api("/api/state")
    try:
        api("/api/native/stop", state["token"])
    except urllib.error.HTTPError as e:
        raise RuntimeError(json.load(e).get("error", "Unable to stop")) from e
    for _ in range(40):
        if ping() is None:
            launchctl("bootout", TARGET, check=False)
            return
        time.sleep(0.25)
    raise RuntimeError("The service did not stop; no forced termination was attempted.")


def login(enabled):
    if enabled:
        if not ours():
            raise RuntimeError("Open Pi Vault first.")
        write_plist(LOGIN, definition())
    else:
        LOGIN.unlink(missing_ok=True)


def connect():
    # Create a local executable wrapper just as the tested restore path does.
    # The embedded setup script is not modified and never receives passwords here.
    path = STATE / "connect-pi.command"
    import tempfile
    fd, temp = tempfile.mkstemp(prefix="connect-", dir=STATE)
    try:
        with os.fdopen(fd, "w") as f:
            f.write("#!/bin/bash\nexec /bin/bash " + shlex.quote(str(BASE / "Connect a Raspberry Pi.command")) + "\n")
        os.chmod(temp, 0o700)
        os.replace(temp, path)
        subprocess.run(["/usr/bin/open", "-a", "Terminal", str(path)], check=True)
    finally:
        Path(temp).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "login-on", "login-off", "login-status", "connect"])
    args = parser.parse_args()
    if sys.platform != "darwin" or os.geteuid() == 0:
        raise SystemExit("Requires a normal macOS user.")
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True)
    actions = {"start": start, "stop": stop, "login-on": lambda: login(True),
               "login-off": lambda: login(False), "login-status": lambda: print("on" if LOGIN.exists() else "off"),
               "connect": connect}
    try:
        actions[args.action]()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
