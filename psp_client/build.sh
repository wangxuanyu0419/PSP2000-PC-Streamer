#!/usr/bin/env bash
# Builds the PSP-2000 client (dist/PSP/GAME/PSPStream/EBOOT.PBP).
# Supports native pspdev ($PSPDEV or psp-gcc in PATH) or Docker (ghcr.io/pspdev/pspdev:v20261203).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/psp_client"
OUT="${PSP_BUILD_DIR:-$ROOT/.build/psp_client}"
DIST="$ROOT/dist/PSP/GAME/PSPStream"
IMAGE="${PSPDEV_IMAGE:-ghcr.io/pspdev/pspdev:v20261203}"

if [ -n "${PSPDEV:-}" ]; then
  export PATH="$PSPDEV/bin:$PATH"
fi

mkdir -p "$OUT" "$DIST"
rm -rf "$OUT"/*
cp "$SRC/Makefile" "$SRC"/src/*.[ch] "$SRC"/assets/*.PNG "$OUT/"

if command -v psp-gcc >/dev/null 2>&1; then
  if [ -z "${PSPDEV:-}" ]; then
    PSPDEV="$(cd "$(dirname "$(command -v psp-gcc)")/.." && pwd)"
    export PSPDEV
  fi
  echo "Building PSPStream with native pspdev ($PSPDEV) ..."
  MAKE_BIN="make"
  if [ -x /Library/Developer/CommandLineTools/usr/bin/make ]; then
    MAKE_BIN="/Library/Developer/CommandLineTools/usr/bin/make"
  fi
  "$MAKE_BIN" -C "$OUT" -j4
elif command -v docker >/dev/null 2>&1; then
  echo "Building PSPStream via Docker ($IMAGE) ..."
  docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$OUT:/build" -w /build "$IMAGE" make -j4
else
  echo "ERROR: Neither psp-gcc nor docker was found." >&2
  echo "Install pspdev from https://github.com/pspdev/pspdev/releases or start Docker." >&2
  exit 1
fi

test -s "$OUT/EBOOT.PBP"
cp "$OUT/EBOOT.PBP" "$DIST/EBOOT.PBP"
[ -e "$DIST/stream.cfg" ] || cp "$SRC/stream.cfg" "$DIST/stream.cfg"
echo "Built $DIST/EBOOT.PBP ($(wc -c <"$DIST/EBOOT.PBP" | tr -d ' ') bytes)"
