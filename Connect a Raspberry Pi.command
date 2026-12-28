#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
echo "Pi Vault — connect a Raspberry Pi"
read -rp "Pi IP address or hostname: " host
read -rp "Pi SSH username (e.g. pi): " user
read -rp "SSH port [22]: " port
port=${port:-22}
[[ "$host" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ && "$user" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ && "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || { echo "Invalid connection details (use IPv4 or a hostname)."; exit 1; }
key="$HOME/.ssh/pi-vault_ed25519"
mkdir -p "$HOME/.ssh"; chmod 700 "$HOME/.ssh"
if [ ! -e "$key" ] && [ ! -e "$key.pub" ]; then
  ssh-keygen -t ed25519 -N '' -C pi-vault -f "$key"
fi
[ -f "$key" ] && [ -f "$key.pub" ] || { echo "Missing private or public key. Review $key"; exit 1; }
chmod 600 "$key"
echo "Use your normal Pi SSH credentials. For a new host, verify its SSH fingerprint before accepting."
echo "The next commands may prompt for your Pi password and sudo password."
echo "Optional: permit Pi Vault to reboot and safely shut down this Pi."
read -rp "Enable or keep power controls for this Pi? [y/N]: " power
power_arg=""
case "$power" in y|Y|yes|YES) power_arg="--power";; esac
remote=$(ssh -p "$port" -l "$user" "$host" 'umask 077; mktemp -d /tmp/pi-vault.XXXXXXXX')
[[ "$remote" =~ ^/tmp/pi-vault\.[a-zA-Z0-9]+$ ]] || { echo "Unexpected remote temporary path."; exit 1; }
cleanup() { ssh -p "$port" -l "$user" "$host" "rm -rf -- '$remote'" >/dev/null 2>&1 || true; }
trap cleanup EXIT
scp -P "$port" pi-setup.sh "$user@$host:$remote/pi-setup.sh"
scp -P "$port" "$key.pub" "$user@$host:$remote/key.pub"
ssh -t -p "$port" -l "$user" "$host" "bash '$remote/pi-setup.sh' '$remote/key.pub' $power_arg"
cleanup
trap - EXIT
echo "Testing restricted backup key..."
ssh -T -F /dev/null -p "$port" -l "$user" -i "$key" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 "$host" info
echo
if [ "$power_arg" = "--power" ]; then
  echo "Testing power-control permission (no reboot or shutdown)..."
  ssh -T -F /dev/null -p "$port" -l "$user" -i "$key" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 "$host" power-status
fi
echo "Success. Add the Pi in the dashboard using $host, $user and port $port, or keep the existing Pi entry."
read -rp "Press Return to close. "
