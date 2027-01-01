#!/usr/bin/env bash
# PSP2000 PC Streamer launcher for macOS and Linux.
#   ./launch-streamer.sh
#   ./launch-streamer.sh --connect 192.168.0.50
#   ./launch-streamer.sh --help
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
. scripts/lib_python.sh
ensure_venv
if ! "$VENV_PY" -c 'import cv2, mss, numpy' >/dev/null 2>&1; then
  echo "Installing streamer dependencies into .venv (first run only) ..."
  venv_install -r pc_streamer/requirements.txt
fi
exec "$VENV_PY" -m pc_streamer --open "$@"
