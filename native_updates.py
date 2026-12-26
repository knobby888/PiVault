"""Read-only check for successful Pi Vault GitHub Actions installer builds.

No authentication, private data, silent installation, or untrusted code execution.
GitHub Actions artifacts require an interactive browser sign-in for download.
"""
import base64
import json
import platform
import re
import urllib.request
import urllib.error
from native_backend import VERSION

REPO = "knobby888/PiVault"
API = "https://api.github.com/repos/" + REPO
WEB = "https://github.com/" + REPO
BRANCH = "mac-app-beta"
MAX_JSON = 1024 * 1024
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def version_key(value):
    match = VERSION_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Unsupported version format")
    major, minor, patch = map(int, match.groups()[:3])
    beta = match.group(4)
    return major, minor, patch, int(beta is None), int(beta or 0)

def fetch_json(path):
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("Invalid update API path")
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "PiVault-Mac-Update/" + VERSION,
    })
    with OPENER.open(req, timeout=8) as response:
        content = response.read(MAX_JSON + 1)
    if len(content) > MAX_JSON:
        raise ValueError("Update metadata was too large")
    return json.loads(content)

def check(fetch=fetch_json, arch=None, current=VERSION):
    arch = arch or platform.machine()
    if arch not in {"x86_64", "arm64"}:
        raise ValueError("Unsupported Mac architecture")
    expected_name = "PiVault-Mac-beta-" + arch
    runs = fetch("/actions/workflows/mac-beta.yml/runs?branch=mac-app-beta&status=success&per_page=5")
    candidates = []
    for run in runs.get("workflow_runs", []):
        if (run.get("head_branch") != BRANCH or run.get("status") != "completed"
                or run.get("conclusion") != "success"
                or (run.get("head_repository") or {}).get("full_name", "").lower() != REPO.lower()):
            continue
        run_id, sha = run.get("id"), run.get("head_sha")
        if type(run_id) is not int or run_id <= 0 or not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            continue
        artifacts = fetch(f"/actions/runs/{run_id}/artifacts?per_page=20").get("artifacts", [])
        artifact = next((a for a in artifacts if a.get("name") == expected_name
                         and a.get("expired") is False and type(a.get("id")) is int and a["id"] > 0), None)
        if not artifact:
            continue
        try:
            source = fetch("/contents/native_backend.py?ref=" + sha)
        except urllib.error.HTTPError as exc:
            # An old Actions run can survive a Git history rewrite even when
            # its original source commit no longer exists. Never trust a build
            # whose source version cannot be recovered.
            if exc.code in (404, 410):
                continue
            raise
        if source.get("encoding") != "base64":
            continue
        try:
            code = base64.b64decode(source["content"]).decode("utf-8")
            match = re.search(r'^VERSION\s*=\s*"([^"\n]+)"\s*$', code, re.MULTILINE)
            if not match:
                continue
            latest = match.group(1)
            key = version_key(latest)
        except (ValueError, KeyError, UnicodeError):
            continue
        candidates.append((key, latest, run_id, artifact["id"]))
        if len(candidates) >= 3:
            break
    if not candidates:
        raise RuntimeError(f"No successful, downloadable {arch} Pi Vault build was found. Try again later.")
    _, latest, run_id, artifact_id = max(candidates)
    return {"current": current, "latest": latest, "available": version_key(latest) > version_key(current),
            "run_url": f"{WEB}/actions/runs/{run_id}",
            "download_url": f"{WEB}/actions/runs/{run_id}/artifacts/{artifact_id}"}
