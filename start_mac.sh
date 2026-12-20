#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

WIDTH="${1:-824}"
HEIGHT="${2:-1200}"
MODE_FLAG="--virtual-display"
if [ "${NO_VIRTUAL:-0}" = "1" ]; then
  MODE_FLAG=""
fi

if ! python3 -c "import mss, numpy, PIL" >/dev/null 2>&1; then
  echo "Installing Python dependencies for macOS..."
  pip3 install -r requirements-mac.txt
fi

echo "Starting Cross-Platform Wireless E-ink Monitor on macOS (${WIDTH}x${HEIGHT})..."
echo "Tip: Grant Screen Recording (and Accessibility for wheel-to-page) to your Terminal if prompted."
exec python3 server.py $MODE_FLAG --width "$WIDTH" --height "$HEIGHT" --port 18770
