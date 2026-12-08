#!/usr/bin/env bash
#
# Update the tree from GitHub.
#
#   bash update.sh            bring the drive in line with the latest code
#   bash update.sh --force    the same, discarding local edits to tracked files
#   bash update.sh --branch X track a branch other than main
#
# Plug the Pico in, open a terminal on the CIRCUITPY drive and run it.  It
# is safe to run repeatedly; when there is nothing new it says so and stops.
#
# Works in Terminal on macOS, any Linux shell, and Git Bash on Windows
# (which comes with Git for Windows).  Run it with `bash update.sh` rather
# than `./update.sh`: CIRCUITPY is a FAT volume and cannot record the
# executable bit.

set -euo pipefail

# ---------------------------------------------------------------------------
# This script lives in the repository it is updating, so a pull can rewrite
# it underneath a shell that is still reading it, which makes bash run
# nonsense.  Run from a copy instead, taken before anything is fetched.
# ---------------------------------------------------------------------------
if [ "${TREE_UPDATE_COPY:-}" != "1" ]; then
    here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    copy="$(mktemp "${TMPDIR:-/tmp}/tree-update.XXXXXX")"
    cat "${BASH_SOURCE[0]}" > "$copy"
    trap 'rm -f "$copy"' EXIT
    TREE_UPDATE_COPY=1 TREE_UPDATE_DIR="$here" bash "$copy" "$@"
    exit $?
fi

REPO="${TREE_UPDATE_DIR:?}"
BRANCH="main"
FORCE=0

while [ $# -gt 0 ]; do
    case "$1" in
        --force) FORCE=1 ;;
        --branch) shift; BRANCH="${1:-main}" ;;
        -h|--help) sed -n '3,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
die()  { printf '\n!! %s\n' "$*" >&2; exit 1; }

cd "$REPO"

# --------------------------------------------------------------- checks ---
command -v git >/dev/null 2>&1 || die "git is not installed, or not on the PATH."
# Keep git's own words here too.  A checkout made by Git for Windows can
# carry a Windows worktree path, which no other git can follow -- and
# swallowing the error turns "cannot chdir to 'D:/'" into the much less
# helpful "not a git repository".
if ! git_said="$(git rev-parse --git-dir 2>&1)"; then
    case "$git_said" in
        *"cannot chdir"*)
            die "Git cannot use the checkout on this drive:

   $git_said

   That is a Windows path, which only Git for Windows understands, so a
   checkout made there cannot be used from WSL or Linux.  Clear it:

       cd \"$REPO\" && git --work-tree=. config --unset core.worktree

   then run this again.  It changes nothing on the drive -- the checkout
   is the drive itself, which is where git looks when nothing says
   otherwise.  (Plain \`git config --unset\` will not do it: git cannot
   start at all until the setting is gone, so the --work-tree is what
   lets it run.)"
            ;;
        *)
            die "$REPO is not a git repository.

   $git_said"
            ;;
    esac
fi
[ -f code.py ] && [ -f boot.py ] || die "$REPO does not look like the tree's drive (no code.py)."

say "Tree drive: $REPO"

# ------------------------------------------------- can the drive be written ---
# Git writes .git/FETCH_HEAD before it writes anything else, so a drive that
# is read-only to this machine fails at the fetch -- and a fetch that fails
# looks for all the world like a network problem.  Check it plainly first,
# and say what is actually wrong, because the cause is never GitHub.
probe_write() {
    probe="$1/.tree-write-probe.$$"
    # The redirection failure is reported by the shell itself, so the
    # whole thing has to go in a subshell to keep it quiet.
    if ( : > "$probe" ) 2>/dev/null; then
        rm -f "$probe"
        return 0
    fi
    return 1
}

if ! probe_write "$REPO" || ! probe_write "$(git rev-parse --git-dir)"; then
    die "The drive is read-only from here, so nothing can be written to it.

   This is not a problem with GitHub or with the update.  The usual causes:

   * CircuitPython still has the flash -- much the likeliest cause.  The
     board decides who owns the filesystem when it boots: with a USB host
     there it leaves it to the computer, and without one it keeps it.  So
     a tree that booted on its own power and was plugged in afterwards is
     read-only to you until it boots again.

     A Pico has no reset button, and pulling the USB lead may not power it
     down: the strip's 5 V supply is tied to the Pico's ground and can
     keep it alive on its own.  So take *both* away -- USB out and the
     strip's supply off -- wait for the lights to die, then plug the USB
     into the computer first, before any other power.  Run this again.

   * In WSL, the drive is mounted by root.  Mount it as yourself:
         sudo mount -t drvfs D: /mnt/d -o metadata,uid=\$(id -u),gid=\$(id -g)
     or, once you are on the drive:  source wsl-mount.sh

   * The volume is write-protected by the operating system."
fi

# --------------------------------------- let the operating system have its
# own files back.  macOS, Windows and Linux all leave bookkeeping on a
# removable volume, and some of it -- System Volume Information above all --
# cannot be deleted by a normal user on Windows.  While git still tracks
# them, every pull tries to, and fails part way through.  Untracking them
# leaves the files alone on disk and takes git out of the argument.  After
# the first run there is nothing left to do here.
ARTEFACTS=(
    "System Volume Information"
    ".fseventsd"
    ".Trashes"
    ".Trash-1000"
    ".metadata_never_index"
    ".Spotlight-V100"
    "boot_out.txt"
    "settings.toml"
    "sd"
)

present_before=()
for path in "${ARTEFACTS[@]}"; do
    [ -e "$path" ] && present_before+=("$path")
done

tracked_artefacts=()
for path in "${ARTEFACTS[@]}"; do
    if git ls-files --error-unmatch -- "$path" >/dev/null 2>&1; then
        tracked_artefacts+=("$path")
    fi
done

if [ ${#tracked_artefacts[@]} -gt 0 ]; then
    step "Taking the operating system's own files out of git"
    for path in "${tracked_artefacts[@]}"; do say "   $path"; done
    git rm -r --cached --quiet --ignore-unmatch -- "${tracked_artefacts[@]}"
    git -c user.name="tree update" -c user.email="tree@localhost" \
        commit -q -m "Stop tracking the drive's operating-system files" || true
    say "   done; the files themselves were not touched"
fi

# ------------------------------------------------------- local changes ---
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    if [ "$FORCE" -eq 1 ]; then
        step "Discarding local changes (--force)"
        git status --short --untracked-files=no | sed 's/^/   /'
        # Do it now rather than relying on the update below: when the drive
        # is already on the latest commit there is no update to do, and the
        # edits would otherwise survive a run that said it discarded them.
        # Only tracked files are touched -- config.json, boot_out.txt and
        # the operating system's own files are untracked and stay put.
        git reset --hard --quiet HEAD
    else
        say ""
        git status --short --untracked-files=no | sed 's/^/   /'
        die "There are local edits to tracked files on the drive (above).
   Save anything you want to keep, then run:  bash update.sh --force"
    fi
fi

# -------------------------------------------------------------- fetch ---
step "Fetching"
# Keep git's own words: "could not reach GitHub" is a guess, and it was the
# wrong guess often enough to be worth not making.
if ! fetch_said="$(git fetch --quiet origin "$BRANCH" 2>&1)"; then
    case "$fetch_said" in
        *"Permission denied"*|*"Read-only file system"*|*"cannot open"*)
            die "The drive went read-only part way through the fetch:

$fetch_said

   Not a network problem.  See the causes listed above -- a full power
   cycle of the board, or a WSL mount owned by root, covers almost every
   case."
            ;;
        *)
            die "Could not reach GitHub.  Is this machine online?

$fetch_said"
            ;;
    esac
fi

before="$(git rev-parse HEAD)"
target="$(git rev-parse "origin/$BRANCH")"

if [ "$before" = "$target" ]; then
    say "Already up to date at ${before:0:7} — nothing to do."
    exit 0
fi

# Nothing in an update should ever remove a file the operating system
# owns.  If one is about to go, the untracking above did not do its job --
# stop, rather than let git start a delete that Windows will refuse to
# finish and leave the drive half-updated.
doomed="$(git diff --name-only --diff-filter=D HEAD "$target" -- "${ARTEFACTS[@]}" 2>/dev/null || true)"
if [ -n "$doomed" ]; then
    say ""
    printf '%s\n' "$doomed" | sed 's/^/   /'
    die "The update would delete the files above, which belong to the operating
   system, not to this project. Stopping rather than leaving the drive
   half-updated. Please report this; it should not be possible."
fi

step "Updating to $(git log -1 --format='%h %s' "origin/$BRANCH")"
git log --oneline "HEAD..origin/$BRANCH" 2>/dev/null | sed 's/^/   /' || true

# reset rather than merge: the drive is somewhere code is deployed to, not
# written on, so it should end up exactly matching the branch.  Files git
# does not track -- the operating system's, config.json, boot_out.txt -- are
# left alone.
git reset --hard --quiet "$target"

# --------------------------------------------------------------- check ---
step "Checking what landed"
missing=()
for path in code.py boot.py tree.py patterns.py buttons.py snake.py pwhash.py \
            lib/neopixel.mpy www/index.html.gz; do
    [ -e "$path" ] || missing+=("$path")
done
[ ${#missing[@]} -eq 0 ] || die "These should be on the drive but are not: ${missing[*]}"

# The whole point of the untracking above: these had to survive.
if [ ${#present_before[@]} -gt 0 ]; then
    lost=()
    for path in "${present_before[@]}"; do
        [ -e "$path" ] || lost+=("$path")
    done
    if [ ${#lost[@]} -gt 0 ]; then
        die "The update removed files belonging to the operating system: ${lost[*]}
   They will be recreated, but this should not have happened."
    fi
fi

# The board serves a prebuilt page; if the sources are newer than the
# bundle, someone committed a change without building it.
if command -v python3 >/dev/null 2>&1 && [ -f tools/build.py ]; then
    newest_src="$(ls -t src/* 2>/dev/null | head -1 || true)"
    if [ -n "$newest_src" ] && [ "$newest_src" -nt www/index.html.gz ]; then
        say "   note: src/ is newer than the built page; run python3 tools/build.py"
    fi
fi

say "   all present"
say ""
say "Updated ${before:0:7} -> ${target:0:7}"
say ""
say "The tree restarts itself as the files land, so it may flicker for a few"
say "seconds. When it settles, eject the drive and power-cycle the board."
