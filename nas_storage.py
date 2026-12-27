"""SMB destinations, using macOS Finder mounts and descriptor-relative I/O.

Never create a mount point or write to an unmounted /Volumes path.
Credentials are handled by Finder/Keychain, not this application.
"""
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import urllib.parse

MOUNT_RE = re.compile(r"^(//.*?) on (/Volumes/[^/]+) \(smbfs(?:,.*)?\)$")
HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
ID_RE = re.compile(r"[0-9a-f]{32}")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def canonical_url(value):
    if not isinstance(value, str) or len(value) > 1024 or any(ord(c) < 32 for c in value):
        raise ValueError("Enter an SMB address such as smb://nas.local/Backups.")
    p = urllib.parse.urlsplit(value.strip())
    if (p.scheme.lower() != "smb" or not HOST_RE.fullmatch(p.netloc)
            or p.query or p.fragment or not p.path.startswith("/")):
        raise ValueError("Use smb://host/share only, without usernames, passwords or ports.")
    share = urllib.parse.unquote(p.path[1:].rstrip("/"))
    if (not share or share in (".", "..") or len(share.encode("utf-8")) > 255
            or any(c in share for c in "/\\\0") or any(ord(c) < 32 for c in share)):
        raise ValueError("Choose one SMB share (not a subfolder).")
    return "smb://" + p.netloc.lower() + "/" + urllib.parse.quote(share, safe="")


def parse_mounts(output):
    found = {}
    for line in output.splitlines():
        m = MOUNT_RE.fullmatch(line)
        if not m:
            continue
        source, path = m.groups()
        try:
            # Drop Finder's username, including domain-qualified accounts.
            host_share = source[2:].rsplit("@", 1)[-1]
            url = canonical_url("smb://" + host_share)
        except (ValueError, UnicodeError):
            continue
        found.setdefault(url, []).append(Path(path))
    return found


def mounts():
    if sys.platform != "darwin":
        return {}
    try:
        out = subprocess.check_output(["/sbin/mount"], timeout=4, text=True)
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_mounts(out)


def mount_root(url):
    url = canonical_url(url)
    roots = mounts().get(url, [])
    # Multiple mounts of one URL are ambiguous; never silently choose.
    if len(roots) != 1:
        raise RuntimeError("NAS share is not uniquely mounted. Connect it in Finder: " + url)
    root = roots[0]
    if root.is_symlink() or not root.is_mount():
        raise RuntimeError("NAS mount disconnected. No backup will be written locally.")
    return root


def connect(url):
    if sys.platform != "darwin":
        raise RuntimeError("NAS connection is available on macOS only.")
    subprocess.Popen(["/usr/bin/open", "-g", canonical_url(url)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def same(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def open_child(parent, name, create):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    if os.fstat(fd).st_dev != os.fstat(parent).st_dev:
        os.close(fd)
        raise RuntimeError("Unexpected filesystem inside NAS share.")
    return fd


class ShareFolder:
    """Hold directory descriptors for the mounted share and exact device folder."""
    def __init__(self, url, identity, create=False):
        if not isinstance(identity, str) or not ID_RE.fullmatch(identity):
            raise ValueError("Invalid device ID.")
        self.url = canonical_url(url)
        self.root = mount_root(self.url)
        self.rootfd = self.basefd = self.fd = None
        self.path = self.root / "PiVault" / identity
        try:
            self.rootfd = os.open(self.root, DIR_FLAGS)
            rootstat = os.fstat(self.rootfd)
            if (not same(rootstat, self.root.stat()) or
                    rootstat.st_dev == self.root.parent.stat().st_dev or
                    mount_root(self.url) != self.root):
                raise RuntimeError("NAS mount changed. Reconnect and retry.")
            self.basefd = open_child(self.rootfd, "PiVault", create)
            self.fd = open_child(self.basefd, identity, create)
            self.check()
        except BaseException:
            self.close()
            raise

    def check(self):
        if (self.fd is None or self.root.is_symlink() or not self.root.is_mount()
                or not same(os.fstat(self.rootfd), self.root.stat())
                or not same(os.fstat(self.fd), self.path.stat())
                or self.path.is_symlink() or self.path.parent.is_symlink()):
            raise RuntimeError("NAS share disconnected or changed; no local fallback.")

    def free(self):
        self.check()
        usage = os.fstatvfs(self.fd)
        return usage.f_bavail * usage.f_frsize

    def close(self):
        for key in ("fd", "basefd", "rootfd"):
            fd = getattr(self, key)
            if fd is not None:
                os.close(fd)
                setattr(self, key, None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __truediv__(self, name):
        return ShareFile(self, name)

    def glob(self, suffix):
        self.check()
        return [self / name for name in os.listdir(self.fd) if name.endswith(suffix[1:])]


class ShareFile:
    """A single filename, opened, removed and renamed relative to a pinned fd."""
    def __init__(self, folder, name):
        if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\0" in name:
            raise ValueError("Invalid NAS filename.")
        self.folder, self.name = folder, name

    def with_name(self, name):
        return self.folder / name

    def open(self, mode, encoding=None):
        self.folder.check()
        flags = {"rb": os.O_RDONLY, "xb": os.O_WRONLY | os.O_EXCL | os.O_CREAT,
                 "x": os.O_WRONLY | os.O_EXCL | os.O_CREAT}[mode]
        fd = os.open(self.name, flags | os.O_NOFOLLOW, 0o600, dir_fd=self.folder.fd)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("NAS file is not a regular file.")
            f = os.fdopen(fd, mode, encoding=encoding)
        except BaseException:
            os.close(fd)
            raise
        return f

    def stat(self):
        self.folder.check()
        return os.stat(self.name, dir_fd=self.folder.fd, follow_symlinks=False)

    def exists(self):
        try:
            self.stat()
            return True
        except FileNotFoundError:
            return False

    def is_symlink(self):
        try:
            return stat.S_ISLNK(self.stat().st_mode)
        except FileNotFoundError:
            return False

    def is_file(self):
        try:
            return stat.S_ISREG(self.stat().st_mode)
        except FileNotFoundError:
            return False

    def read_text(self):
        with self.open("rb") as f:
            return f.read().decode("utf-8")

    def unlink(self, missing_ok=False):
        self.folder.check()
        try:
            os.unlink(self.name, dir_fd=self.folder.fd)
        except FileNotFoundError:
            if not missing_ok:
                raise

    def replace(self, dest):
        self.folder.check()
        if dest.folder is not self.folder:
            raise ValueError("Cannot move files between backup destinations.")
        os.replace(self.name, dest.name, src_dir_fd=self.folder.fd, dst_dir_fd=self.folder.fd)
