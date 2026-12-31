#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
echo "Pi Vault — connect LibreELEC"
echo "Enable SSH in Kodi → LibreELEC settings → Services. Use your existing root password."
read -rp "LibreELEC IP address or hostname: " host
read -rp "SSH port [22]: " port
port=${port:-22}
[[ "$host" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ && "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || { echo "Invalid connection details."; exit 1; }
key="$HOME/.ssh/pi-vault-libreelec_ed25519"
mkdir -p "$HOME/.ssh"; chmod 700 "$HOME/.ssh"
if [ ! -e "$key" ] && [ ! -e "$key.pub" ]; then
    ssh-keygen -t ed25519 -N '' -C pi-vault-libreelec -f "$key"
fi
[ -f "$key" ] && [ -f "$key.pub" ] || { echo "Missing key pair; review $key"; exit 1; }
chmod 600 "$key"
ssh-keygen -lf "$key.pub" >/dev/null
read -r keytype keydata _ < "$key.pub"
[[ "$keytype" == ssh-ed25519 && "$keydata" =~ ^[A-Za-z0-9+/=]+$ ]] || exit 1
echo "Verify the SSH host fingerprint before accepting a new host."
ssh -T -p "$port" -l root -o StrictHostKeyChecking=ask "$host" "sh -s -- '$keydata'" < libreelec-setup.sh
echo "Testing restricted backup key..."
ssh -T -F /dev/null -p "$port" -l root -i "$key" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 "$host" libreelec-info
echo "Success. Add a device in Pi Vault, choose LibreELEC, and enter $host, root, port $port."
read -rp "Press Return to close. "
