#!/usr/bin/env bash
# Mount the Pico's drive inside WSL and drop you into it.
#
#   source wsl-mount.sh          # D: -> /mnt/d, then cd there
#   source wsl-mount.sh e        # some other drive letter
#
# It has to be *sourced*, not run: a script runs in its own shell, so a `cd`
# inside it dies with the script.  `source` runs it in the shell you are
# sitting in, so the `cd` sticks.  `.` is short for `source`.
#
# Chicken and egg: this file lives on the drive it mounts, so the very first
# time you cannot reach it.  Copy it to your home directory once --
#
#   cp /mnt/d/wsl-mount.sh ~/wsl-mount.sh
#
# -- and from then on `source ~/wsl-mount.sh` from anywhere.

_wsl_mount() {
  local letter="${1:-d}"
  letter="${letter%%:*}"                                   # "D:" -> "D"
  letter="$(printf '%s' "$letter" | tr '[:upper:]' '[:lower:]')"

  if [ -z "$letter" ] || [ "${#letter}" -ne 1 ]; then
    echo "wsl-mount: '$1' is not a drive letter" >&2
    return 2
  fi

  local mnt="/mnt/$letter"
  local win="${letter^^}:"

  if ! grep -qi microsoft /proc/version 2>/dev/null; then
    echo "wsl-mount: this only makes sense inside WSL" >&2
    return 2
  fi

  # Already mounted and holding something?  Nothing to do.
  if mountpoint -q "$mnt" 2>/dev/null || [ -n "$(ls -A "$mnt" 2>/dev/null)" ]; then
    echo "wsl-mount: $win is already at $mnt"
  else
    [ -d "$mnt" ] || sudo mkdir -p "$mnt" || return 1
    # drvfs is WSL's Windows-filesystem driver.  metadata/noatime keep git
    # from rewriting every file's mode, and cut the writes to the flash.
    if sudo mount -t drvfs "$win" "$mnt" -o metadata,noatime,uid="$(id -u)",gid="$(id -g)"; then
      echo "wsl-mount: mounted $win at $mnt"
    else
      echo "wsl-mount: could not mount $win -- is the Pico plugged in?" >&2
      return 1
    fi
  fi

  cd "$mnt" || return 1
  echo "wsl-mount: now in $PWD"
}

# Sourced, or run as a program?  $0 is the shell's own name when sourced.
case "${0##*/}" in
  wsl-mount.sh)
    _wsl_mount "$@"
    status=$?
    echo
    echo "Heads up: you ran this instead of sourcing it, so the 'cd' did not"
    echo "stick in your shell.  Next time:  source ${0}"
    exit $status
    ;;
  *)
    _wsl_mount "$@"
    ;;
esac
