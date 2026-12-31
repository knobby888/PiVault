#!/bin/sh
# Streamed over a trusted, ordinary root SSH session. No system partition writes.
set -eu
[ "$(id -u)" = 0 ] || { echo "Use the LibreELEC root SSH account." >&2; exit 1; }
grep -Eq '^ID="?libreelec"?$' /etc/os-release || { echo "This is not LibreELEC." >&2; exit 1; }
[ "$#" = 1 ] || exit 1
case "$1" in ''|*[!A-Za-z0-9+/=]*) echo "Invalid public key" >&2; exit 1;; esac
keydata=$1
# Fail before creating any paths if the persistent storage is unavailable.
/usr/bin/python3 -I -c 'import os,tarfile,fcntl; assert os.path.ismount("/storage"), "LibreELEC storage not mounted"'
umask 077
dir=/storage/.config/pi-vault
keys=/storage/.ssh/authorized_keys
[ ! -L /storage/.config ] && [ ! -L "$dir" ] && [ ! -L /storage/.ssh ] || { echo "Unexpected symlink in setup path" >&2; exit 1; }
mkdir -p "$dir" /storage/.ssh
chmod 700 "$dir" /storage/.ssh
[ ! -L "$keys" ] && [ ! -L "$dir/backup.py" ] || { echo "Unexpected symlink in setup path" >&2; exit 1; }
entry="restrict,command=\"/usr/bin/python3 -I $dir/backup.py\" ssh-ed25519 $keydata pi-vault-libreelec"
if [ -f "$keys" ] && grep -Fq "$keydata" "$keys" && ! grep -Fxq "$entry" "$keys"; then
    echo "Key already exists with different permissions; review authorized_keys." >&2
    exit 1
fi
tmp=$(mktemp "$dir/.setup.XXXXXXXX")
trap 'rm -f "$tmp"' EXIT
cat > "$tmp" <<'HELPER'
#!/usr/bin/python3
# Native-compatible LibreELEC GNU tar, streamed to the Mac.
import fcntl
import os
from pathlib import Path
import re
import socket
import stat
import sys
import tarfile

ROOTS = (".kodi", ".config", ".cache")
EXCLUDED = {".kodi/addons/packages", ".kodi/addons/temp", ".kodi/temp",
            ".config/pi-vault"}

def archive_settings(storage, output, mounts=()):
    storage = Path(storage)
    device = storage.stat().st_dev
    def add(archive, path, relative):
        if relative in EXCLUDED or str(path) in mounts:
            return
        st = path.lstat()
        if st.st_dev != device:
            return
        # The system backup preserves symlinks but never follows them.
        if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            return
        archive.add(str(path), arcname="storage/" + relative, recursive=False)
        if stat.S_ISDIR(st.st_mode):
            for child in sorted(path.iterdir()):
                add(archive, child, relative + "/" + child.name)

    for name in ROOTS:
        path = storage / name
        if not path.is_dir() or path.is_symlink() or str(path) in mounts or path.stat().st_dev != device:
            raise RuntimeError("Missing or unsupported settings directory: " + name)
    with tarfile.open(fileobj=output, mode="w|", format=tarfile.GNU_FORMAT) as archive:
        for name in ROOTS:
            add(archive, storage / name, name)

def main():
    if os.geteuid() != 0:
        raise RuntimeError("LibreELEC root account required")
    if not re.search(r'^ID="?libreelec"?$', Path("/etc/os-release").read_text(), re.M):
        raise RuntimeError("This is not LibreELEC")
    action = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if action not in ("libreelec-info", "libreelec-backup"):
        raise RuntimeError("This key permits only Pi Vault LibreELEC backup and information")
    if not os.path.ismount("/storage"):
        raise RuntimeError("LibreELEC storage is not mounted")
    for name in ROOTS:
        path = Path("/storage") / name
        if not path.is_dir() or path.is_symlink():
            raise RuntimeError("Missing settings directory: " + name)
    if action == "libreelec-info":
        print(socket.gethostname() + "\t/storage\t0")
        return
    os.umask(0o077)
    # No temporary archive or network share credentials on the Kodi machine.
    with open("/run/pi-vault-libreelec.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        mounts = {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
                  for line in Path("/proc/self/mountinfo").read_text().splitlines()}
        archive_settings("/storage", sys.stdout.buffer, mounts)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("LibreELEC backup: " + str(exc), file=sys.stderr)
        sys.exit(1)
HELPER
echo "Detected LibreELEC settings:"
SSH_ORIGINAL_COMMAND=libreelec-info /usr/bin/python3 -I "$tmp"
chmod 700 "$tmp"
mv -f "$tmp" "$dir/backup.py"
touch "$keys"
chmod 600 "$keys"
if ! grep -Fxq "$entry" "$keys"; then printf '\n%s\n' "$entry" >> "$keys"; fi
echo "LibreELEC backup key installed. Existing SSH access and Kodi settings unchanged."
