#!/bin/bash
# Run as the ordinary SSH user on a Raspberry Pi.
set -euo pipefail
if [ "$EUID" -eq 0 ] || [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || { [ "$#" -eq 2 ] && [ "$2" != "--power" ]; }; then
  echo "Run as your Pi SSH user: bash pi-setup.sh PUBLIC_KEY_FILE [--power]" >&2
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
[ "$#" -eq 1 ] || die "Expected a supported Pi Vault command"
# Power actions require a root-owned per-user opt-in marker as well as
# exact sudoers entries (some Pi OS users already have broad sudo rights).
case "$1" in
  power-status|reboot|shutdown)
    caller=${SUDO_USER:-}
    [[ "$caller" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]] || die "Power controls not enabled"
    [ -f "/etc/pi-vault-power/$caller" ] && [ ! -L "/etc/pi-vault-power/$caller" ] || die "Power controls not enabled; run Connect again"
    ;;
esac
# Both imaging and power requests share the same root-only lock.
case "$1" in
  power-status)
    cat /proc/sys/kernel/random/boot_id
    exit 0
    ;;
  reboot|shutdown)
    umask 077
    exec 9>/run/lock/pi-vault-backup.lock
    flock -n 9 || die "An image or power operation is running on this Pi"
    pending=/run/pi-vault-power-pending
    [ ! -e "$pending" ] || die "A power command has already been accepted"
    # Block new images until reboot/poweroff (the volatile /run flag clears at boot).
    (set -o noclobber; : > "$pending") || die "Power operation already pending"
    target=reboot
    [ "$1" != shutdown ] || target=poweroff
    if ! systemctl --no-block "$target"; then
      rm -f -- "$pending"
      die "Systemd refused the power command"
    fi
    printf 'PIVAULT_POWER_ACCEPTED\n'
    exit 0
    ;;
esac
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
    flock -n 9 || die "An image or power operation is running on this Pi"
    [ ! -e /run/pi-vault-power-pending ] || die "A shutdown or reboot is pending"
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
  info|image|power-status|reboot|shutdown) exec /usr/bin/sudo -n /usr/local/sbin/pi-vault-backup "$SSH_ORIGINAL_COMMAND" ;;
  *) echo "This key is restricted to authorised Pi Vault commands." >&2; exit 1 ;;
esac
WRAPPER
permissions="/usr/local/sbin/pi-vault-backup info, /usr/local/sbin/pi-vault-backup image"
if [ "${2:-}" = "--power" ]; then
  permissions="$permissions, /usr/local/sbin/pi-vault-backup power-status, /usr/local/sbin/pi-vault-backup reboot, /usr/local/sbin/pi-vault-backup shutdown"
fi
printf '%s ALL=(root) NOPASSWD: %s\n' "$user" "$permissions" > "$tmp/sudoers"
sudo visudo -cf "$tmp/sudoers"
# Check the helper before installing anything.
echo "Detected Pi storage:"
sudo /bin/bash "$tmp/helper" info
sudo install -o root -g root -m 0755 "$tmp/helper" /usr/local/sbin/pi-vault-backup
sudo install -o root -g root -m 0755 "$tmp/wrapper" /usr/local/bin/pi-vault-ssh
sudo install -o root -g root -m 0440 "$tmp/sudoers" "/etc/sudoers.d/pi-vault-$user"
sudo install -d -o root -g root -m 0755 /etc/pi-vault-power
if [ "${2:-}" = "--power" ]; then
  : > "$tmp/power-enabled"
  sudo install -o root -g root -m 0644 "$tmp/power-enabled" "/etc/pi-vault-power/$user"
else
  sudo rm -f -- "/etc/pi-vault-power/$user"
fi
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
