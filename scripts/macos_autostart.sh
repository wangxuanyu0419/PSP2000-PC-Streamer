#!/usr/bin/env bash
# Manages the macOS background LaunchAgent for PSP2000 PC Streamer (zero-touch Auto-Discover mode on login).
#   ./scripts/macos_autostart.sh install
#   ./scripts/macos_autostart.sh status
#   ./scripts/macos_autostart.sh uninstall
set -euo pipefail

[ "$(uname -s)" = Darwin ] || { echo "ERROR: macos_autostart.sh is for macOS only." >&2; exit 1; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.psp2000.pcstreamer"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/Library/Logs/PSP2000-PC-Streamer"

action="${1:-status}"

case "$action" in
  install)
    cd "$ROOT"
    . scripts/lib_python.sh
    ensure_venv
    if ! "$VENV_PY" -c 'import cv2, mss, numpy' >/dev/null 2>&1; then
      echo "Installing streamer dependencies into .venv ..."
      venv_install -r pc_streamer/requirements.txt
    fi
    PY_ABS="$(cd "$(dirname "$VENV_PY")" && pwd)/$(basename "$VENV_PY")"
    mkdir -p "$HOME/Library/LaunchAgents" "$LOG_DIR"
    cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY_ABS</string>
    <string>$ROOT/pc_streamer/main.py</string>
    <string>--auto</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$ROOT</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$LOG_DIR/streamer.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/streamer.err.log</string>
</dict>
</plist>
EOF
    launchctl unload "$PLIST" >/dev/null 2>&1 || true
    launchctl load -w "$PLIST"
    echo "Installed and started $LABEL (Auto-Discover mode)."
    echo "  Control UI: http://127.0.0.1:12581"
    echo "  Logs:       $LOG_DIR/streamer.log"
    ;;
  uninstall)
    if [ -f "$PLIST" ]; then
      launchctl unload -w "$PLIST" >/dev/null 2>&1 || true
      rm -f "$PLIST"
      echo "Removed $LABEL."
    else
      echo "$LABEL is not installed."
    fi
    ;;
  status)
    if launchctl list | grep -q "$LABEL"; then
      echo "$LABEL is RUNNING."
      launchctl list | grep "$LABEL"
    else
      echo "$LABEL is NOT running."
    fi
    ;;
  *)
    echo "Usage: $0 {install|status|uninstall}" >&2
    exit 1
    ;;
esac
