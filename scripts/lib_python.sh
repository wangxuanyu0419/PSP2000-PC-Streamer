# shellcheck shell=bash
# Shared by setup_mac_dev.sh and launch-streamer.sh. Source it from the suite folder. Works with the bash 3.2 of macOS.
VENV_DIR="${PSP2000_VENV:-.venv}"
VENV_PY="$VENV_DIR/bin/python"

# The pinned packages have wheels for Python 3.11 to 3.13. The python3 of Apple's command line tools is 3.9.
find_python() {
  local name
  for name in python3.12 python3.13 python3.11 python3; do
    if command -v "$name" >/dev/null 2>&1 &&
       "$name" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 13))' 2>/dev/null; then
      command -v "$name"
      return 0
    fi
  done
  return 1
}

ensure_venv() {
  local python
  if [ -x "$VENV_PY" ] && "$VENV_PY" -c '' 2>/dev/null; then return 0; fi
  if [ -e "$VENV_DIR" ]; then
    echo "ERROR: $VENV_DIR exists but does not work on this computer. Rename or remove it, then start again." >&2
    return 1
  fi
  echo "Creating the Python environment in $VENV_DIR ..."
  if command -v uv >/dev/null 2>&1; then
    uv venv --quiet --python 3.12 "$VENV_DIR"           # uv downloads Python 3.12 if it is missing
  elif python="$(find_python)"; then
    "$python" -m venv "$VENV_DIR"
  else
    echo "ERROR: Python 3.11, 3.12 or 3.13 is needed. Install one of these and start again:" >&2
    echo "  brew install uv            (uv then fetches Python by itself)" >&2
    echo "  brew install python@3.12" >&2
    return 1
  fi
}

venv_install() {
  if command -v uv >/dev/null 2>&1; then
    uv pip install --quiet --python "$VENV_PY" "$@"
  else
    "$VENV_PY" -m pip install --quiet --disable-pip-version-check "$@"
  fi
}
