#!/bin/bash
# Run as the ordinary SSH user on a Raspberry Pi.
set -euo pipefail
if [ "$EUID" -eq 0 ] || [ "$#" -ne 1 ]; then
  echo "Run as your Pi SSH user: bash pi-setup.sh PUBLIC_KEY_FILE" >&2
  exit 1
fi
user=$(id -un)
[[ "$user" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]] || { echo "Unsupported username"; exit 1; }
read -r keytype keydata _ < "$1"
[[ "$keytype" == ssh-ed25519 && "$keydata" =~ ^[A-Za-z0-9+/=]+$ ]] || { echo "Expected an Ed25519 public key"; exit 1; }
ssh-keygen -lf "$1" >/dev/null
sudo -v
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/helper" <<'HELPER'
#!/bin/bash
set -euo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin
die() { echo "$*" >&2; exit 1; }
[ "$#" -eq 1 ] || die "Expected info or image"
# Only image a conventional single-disk Linux root partition.
source_dev=$(findmnt -n -o SOURCE --target /)
source_dev=$(readlink -f "$source_dev")
[[ "$source_dev" == /dev/* && -b "$source_dev" ]] || die "Unsupported root filesystem"
parent=$(lsblk -ndo PKNAME "$source_dev")
[[ "$parent" =~ ^[A-Za-z0-9]+$ ]] || die "Root must be a partition on a single physical disk"
disk="/dev/$parent"
[ "$(lsblk -ndo TYPE "$disk")" = disk ] || die "Unsupported root storage"
# If /boot or /boot/firmware is a separate mounted partition, ensure it is on this disk.
for point in /boot /boot/firmware; do
  if mountpoint -q "$point"; then
    part=$(findmnt -n -o SOURCE --mountpoint "$point")
    part=$(readlink -f "$part")
    [ "$(lsblk -ndo PKNAME "$part")" = "$parent" ] || die "Boot is on another disk"
  fi
done
bytes=$(blockdev --getsize64 "$disk")
case "$1" in
  info) printf '%s\t%s\t%s\n' "$(hostname)" "$disk" "$bytes" ;;
  image)
    # Root-only lock prevents two simultaneous images of this Pi.
    umask 077
    exec 9>/run/lock/pi-vault-backup.lock
    flock -n 9 || die "An image is already running on this Pi"
    sync
    exec dd if="$disk" bs=4M iflag=fullblock status=none
    ;;
  *) die "Unsupported command" ;;
esac
HELPER
cat > "$tmp/wrapper" <<'WRAPPER'
#!/bin/bash
set -euo pipefail
case "${SSH_ORIGINAL_COMMAND:-}" in
  info|image) exec /usr/bin/sudo -n /usr/local/sbin/pi-vault-backup "$SSH_ORIGINAL_COMMAND" ;;
  *) echo "This key is restricted to Pi Vault backups." >&2; exit 1 ;;
esac
WRAPPER
printf '%s ALL=(root) NOPASSWD: /usr/local/sbin/pi-vault-backup info, /usr/local/sbin/pi-vault-backup image\n' "$user" > "$tmp/sudoers"
sudo visudo -cf "$tmp/sudoers"
# Check the helper before installing anything.
echo "Detected Pi storage:"
sudo /bin/bash "$tmp/helper" info
sudo install -o root -g root -m 0755 "$tmp/helper" /usr/local/sbin/pi-vault-backup
sudo install -o root -g root -m 0755 "$tmp/wrapper" /usr/local/bin/pi-vault-ssh
sudo install -o root -g root -m 0440 "$tmp/sudoers" "/etc/sudoers.d/pi-vault-$user"
umask 077
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
touch "$HOME/.ssh/authorized_keys"
chmod 600 "$HOME/.ssh/authorized_keys"
entry="restrict,command=\"/usr/local/bin/pi-vault-ssh\" $keytype $keydata pi-vault"
if grep -Fqx "$entry" "$HOME/.ssh/authorized_keys"; then
  echo "Backup key already installed."
elif grep -Fq "$keydata" "$HOME/.ssh/authorized_keys"; then
  echo "This key already exists with different options. Review authorized_keys before continuing." >&2
  exit 1
else
  printf '\n%s\n' "$entry" >> "$HOME/.ssh/authorized_keys"
fi
echo "Pi Vault setup complete. Ordinary SSH login has not been changed."
