#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
echo "Pi Vault will run whenever you log into your Mac."
echo "If Pi Vault is currently open in Terminal, stop it with Control-C first."
read -rp "Install background service? [y/N] " answer
[[ "$answer" =~ ^[yY]$ ]] || exit 0
python3 app.py --install-agent
open http://127.0.0.1:8765
read -rp "Press Return to close. "
