#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
echo "This stops the background service. Wait until all backup jobs are finished."
read -rp "Remove background service? [y/N] " answer
[[ "$answer" =~ ^[yY]$ ]] || exit 0
python3 app.py --uninstall-agent
read -rp "Press Return to close. "
