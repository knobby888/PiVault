#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if ! python3 -c 'import sys; assert sys.version_info >= (3,9)' 2>/dev/null; then
  echo "Pi Vault needs Python 3.9 or later. Install Python 3 from python.org first."
  read -rp "Press Return to close. "
  exit 1
fi
exec python3 app.py --open
