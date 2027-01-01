#!/usr/bin/env bash
# Copies dist/PSP/GAME/PSPStream to a USB-mounted PSP memory stick on macOS.
# Existing user edits to stream.cfg on the stick are preserved unless --reset-config is passed.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/scripts/lib_psp.sh"
EJECT=0
VOLUME=""

usage() {
  cat <<'EOF'
./scripts/deploy_psp_mac.sh [options]
  --volume "/Volumes/NAME"   PSP memory stick path (default: auto-detect)
  --reset-config             overwrite stream.cfg on the memory stick
  --eject                    safely eject the memory stick when finished
  --dry-run                  show what would be copied without writing
  --yes                      do not prompt for confirmation
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --volume) VOLUME="${2:?--volume needs a path}"; shift ;;
    --reset-config) RESET_CONFIG=1 ;;
    --eject) EJECT=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --yes) ASSUME_YES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
  shift
done

require_macos
DIST="$ROOT/dist/PSP/GAME"
[ -s "$DIST/PSPStream/EBOOT.PBP" ] || die "$DIST/PSPStream/EBOOT.PBP is missing; run ./psp_client/build.sh first"
find_psp_volume "$VOLUME"
install_apps "$DIST" PSPStream
finish_volume
