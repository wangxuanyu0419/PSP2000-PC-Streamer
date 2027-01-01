# shellcheck shell=bash
# Shared by prepare_psp_ark4.sh, import_and_deploy_psp.sh and deploy_to_psp.sh: find the memory stick, copy with verification, clean up.
# Works with the bash 3.2 and the BSD tools of macOS.

VOLUMES_ROOT="${PSP2000_VOLUMES_ROOT:-/Volumes}"        # changed by the tests only
ASSUME_YES=0
DRY_RUN=0
COPIED=0
UNCHANGED=0

RESET_CONFIG=0

die()  { echo "ERROR: $*" >&2; exit 1; }
note() { echo "  $*"; }

confirm() {
  local answer
  [ "$ASSUME_YES" = 1 ] && return 0
  [ "$DRY_RUN" = 1 ] && return 0
  [ -t 0 ] || die "no terminal to ask on; add --yes if you are sure"
  printf '%s [y/N] ' "$1"
  read -r answer
  case "$answer" in y|Y|yes|YES) return 0 ;; *) return 1 ;; esac
}

# One value of "diskutil info", empty if it is missing.
disk_value() {
  "${PSP2000_PLISTBUDDY:-/usr/libexec/PlistBuddy}" -c "Print :$2" "$1" 2>/dev/null || true
}

# Prints the reason why a volume must not be written, or nothing if it is a suitable memory stick.
volume_problem() {
  local volume="$1" plist fs mount writable bus removable ejectable
  [ -d "$volume" ] || { echo "it does not exist"; return; }
  [ -L "$volume" ] && { echo "it is a link (the macOS system disk appears like this)"; return; }
  [ "$(cd "$volume" && pwd -P)" != / ] || { echo "it is the system disk"; return; }
  plist="$(mktemp "${TMPDIR:-/tmp}/psp2000.XXXXXX")"
  if ! diskutil info -plist "$volume" >"$plist" 2>/dev/null; then
    rm -f "$plist"; echo "diskutil does not know it"; return
  fi
  fs="$(disk_value "$plist" FilesystemType)"
  mount="$(disk_value "$plist" MountPoint)"
  writable="$(disk_value "$plist" WritableVolume)"
  bus="$(disk_value "$plist" BusProtocol)"
  removable="$(disk_value "$plist" RemovableMedia)"
  ejectable="$(disk_value "$plist" Ejectable)"
  rm -f "$plist"
  if [ "$mount" != "$volume" ]; then echo "it is a folder, not a mounted disk"
  elif [ "$fs" != msdos ]; then echo "its file system is '$fs'; the PSP needs FAT32 (format the stick on the PSP)"
  elif [ "$bus" != USB ] && [ "$bus" != "Secure Digital" ] && [ "$removable" != true ] && [ "$ejectable" != true ]; then
    echo "it is not a removable disk"
  elif [ "$writable" = false ]; then echo "it is write-protected (check the LOCK switch)"
  fi
}

# Sets PSP_VOLUME. $1 = path given by the user, or empty for automatic search.
find_psp_volume() {
  local wanted="$1" volume problem found=0
  if [ -n "$wanted" ]; then
    wanted="${wanted%/}"
    [ "$(dirname "${wanted:-/}")" = "$VOLUMES_ROOT" ] || die "'$1' is not a volume directly under $VOLUMES_ROOT"
    case "$(basename "$wanted")" in .|..) die "'$1' is not a volume" ;; esac
    problem="$(volume_problem "$wanted")"
    [ -z "$problem" ] || die "will not write to '$wanted': $problem"
    PSP_VOLUME="$wanted"
    return 0
  fi
  for volume in "$VOLUMES_ROOT"/*; do
    [ -d "$volume/PSP" ] || continue
    problem="$(volume_problem "$volume")"
    if [ -n "$problem" ]; then note "skipped $volume: $problem"; continue; fi
    found=$((found + 1))
    PSP_VOLUME="$volume"
    note "found $volume"
  done
  [ "$found" -gt 0 ] || die "no PSP memory stick found. On the PSP: Settings > USB Connection, then start again.
  A new stick without a PSP folder: format it on the PSP, or name it with --volume \"$VOLUMES_ROOT/NAME\"."
  [ "$found" -eq 1 ] || die "more than one possible stick; choose one with --volume \"$VOLUMES_ROOT/NAME\""
}

free_kb() { df -Pk "$1" | awk 'NR == 2 { print $4 }'; }

# need_space KB: stops before the stick runs full in the middle of a copy (10 MB reserve).
need_space() {
  local free
  free="$(free_kb "$PSP_VOLUME")"
  [ "$free" -ge $(($1 + 10240)) ] || die "not enough space on $PSP_VOLUME: $(($1 / 1024)) MB needed, $((free / 1024)) MB free"
}

# copy_file SOURCE TARGET: skips identical files, compares after writing.
# cat instead of cp: cp would also copy macOS attributes, which land on FAT as "._" files.
copy_file() {
  if [ -f "$2" ] && cmp -s "$1" "$2"; then UNCHANGED=$((UNCHANGED + 1)); return 0; fi
  COPIED=$((COPIED + 1))
  if [ "$DRY_RUN" = 1 ]; then note "would copy ${2#"$PSP_VOLUME"/}"; return 0; fi
  mkdir -p "$(dirname "$2")"
  cat "$1" >"$2" || die "writing $2 failed"
  cmp -s "$1" "$2" || die "$2 differs after writing; the memory stick or the cable may be faulty"
  if [ $((COPIED % 500)) = 0 ]; then note "$COPIED files copied ..."; fi
}

# Total size in KB of the files listed on stdin (relative to $1) that are missing or different in size on $2.
# A replaced file is counted in full, which is on the safe side.
missing_kb() {
  local rel size old total=0
  while IFS= read -r rel; do
    size="$(wc -c <"$1/$rel")"
    old=-1
    [ -f "$2/$rel" ] && old="$(wc -c <"$2/$rel")"
    [ "$size" -eq "$old" ] || total=$((total + size / 1024 + 33))       # up to one 32 KB cluster of waste per file
  done
  echo "$total"
}

sha256() { shasum -a 256 "$1" | awk '{ print $1 }'; }

# The files of one application below $1/$2. The saves folder of the player lives on the stick only: never read from the source.
app_files() {
  (cd "$1/$2" && find . \( -path ./saves -o -name __pycache__ \) -prune -o \
     -type f ! -name '._*' ! -name .DS_Store -print | sed 's|^\./||' | LC_ALL=C sort)
}

# install_apps SOURCE APP...: copies applications (or parts of them) to PSP/GAME on the stick.
# Saves and settings on the stick are kept, nothing is deleted.
install_apps() {
  local source="$1" app rel target kb=0
  shift
  for app in "$@"; do kb=$((kb + $(app_files "$source" "$app" | missing_kb "$source/$app" "$PSP_VOLUME/PSP/GAME/$app"))); done
  need_space "$kb"
  echo "Copy to $PSP_VOLUME/PSP/GAME: $* (about $((kb / 1024 + 1)) MB new)"
  confirm "Continue?" || die "stopped, nothing was written"
  for app in "$@"; do
    target="$PSP_VOLUME/PSP/GAME/$app"
    while IFS= read -r rel; do
      case "$rel" in
        player.cfg|stream.cfg)
          if [ "$RESET_CONFIG" = 0 ] && [ -f "$target/$rel" ] && ! cmp -s "$source/$app/$rel" "$target/$rel"; then
            note "kept your $app/$rel"; continue
          fi ;;
      esac
      copy_file "$source/$app/$rel" "$target/$rel"
    done < <(app_files "$source" "$app")
    if [ -d "$target/saves" ]; then note "$app/saves untouched ($(find "$target/saves" -type f ! -name '._*' | wc -l | tr -d ' ') files)"; fi
  done
  echo "Copied $COPIED files, $UNCHANGED were already up to date."
}

# Removes the files that macOS adds. The PSP lists "._" files as "Corrupted Data".
clean_macos_files() {
  [ "$DRY_RUN" = 1 ] && return 0
  if command -v dot_clean >/dev/null 2>&1; then dot_clean -m "$PSP_VOLUME/PSP" 2>/dev/null || true; fi
  find "$PSP_VOLUME/PSP" -type f \( -name '._*' -o -name .DS_Store \) -exec rm -f {} +
}

finish_volume() {
  clean_macos_files
  sync
  if [ "$DRY_RUN" = 1 ]; then echo "Dry run: nothing was written."; return 0; fi
  if [ "$EJECT" = 1 ]; then
    diskutil eject "$PSP_VOLUME" >/dev/null && echo "Ejected. You can leave USB mode on the PSP (Circle)."
  else
    echo "Before you leave USB mode on the PSP: diskutil eject \"$PSP_VOLUME\""
  fi
}

require_macos() {
  [ "$(uname -s)" = Darwin ] || die "this script is for macOS"
}
