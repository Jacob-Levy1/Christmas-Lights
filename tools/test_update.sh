#!/usr/bin/env bash
#
# Check update.sh against a pretend CIRCUITPY drive.
#
#     bash tools/test_update.sh
#
# The drive starts where a real one does: cloned at an older commit that
# still tracked the operating system's files.  The point of most of these
# checks is that those files survive, because on Windows git cannot delete
# "System Volume Information" and a plain pull stops there half-done.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

FAILED=0
# check <name> <command...> -- passes when the command succeeds
check() {
    local name="$1"; shift
    if "$@" >/dev/null 2>&1; then printf 'PASS %s\n' "$name"
    else printf 'FAIL %s\n' "$name"; FAILED=$((FAILED + 1)); fi
}
# checkn <name> <command...> -- passes when the command FAILS
checkn() {
    local name="$1"; shift
    if "$@" >/dev/null 2>&1; then printf 'FAIL %s\n' "$name"; FAILED=$((FAILED + 1))
    else printf 'PASS %s\n' "$name"; fi
}
same() { [ "$1" = "$2" ]; }
tracked() { git ls-files --error-unmatch -- "$1" >/dev/null 2>&1; }
any_artefact_tracked() {
    git ls-files | grep -qiE "System Volume|fseventsd|Trash|metadata|boot_out|settings\.toml"
}
clean_tree() { [ -z "$(git status --porcelain --untracked-files=no)" ]; }

# The drive is made by cloning, so everything except update.sh itself is
# tested as committed, not as it sits in the working tree.  Say so up front
# rather than let an uncommitted .gitignore look like a broken test.
PENDING="$(git -C "$ROOT" status --porcelain -- .gitignore .gitattributes)"
if [ -n "$PENDING" ]; then
    echo "note: .gitignore/.gitattributes have uncommitted changes, which this"
    echo "      test cannot see -- it clones, so it checks committed state."
    echo "$PENDING" | sed 's/^/      /'
    echo
fi

# An origin, and a drive sitting on the commit before the artefacts were
# untracked -- the state a drive cloned months ago would be in.
git clone --quiet --bare "$ROOT" "$WORK/origin.git"
BRANCH="$(git -C "$ROOT" rev-parse --abbrev-ref HEAD)"
git --git-dir="$WORK/origin.git" symbolic-ref HEAD "refs/heads/$BRANCH"
# The commit that removed the artefacts; its parent is a drive that still
# has them, which is where a long-untouched clone sits.
REMOVED="$(git -C "$ROOT" log --format=%H --all -- "System Volume Information" | head -1)"
[ -n "$REMOVED" ] || { echo "cannot find the commit that untracked the artefacts"; exit 1; }
OLD="$REMOVED^"

git clone --quiet "$WORK/origin.git" "$WORK/drive"
cd "$WORK/drive"
git checkout --quiet "$OLD"
git checkout --quiet -B main

ARTEFACTS=("System Volume Information/IndexerVolumeGuid" ".fseventsd/no_log"
           ".Trashes" ".Trash-1000" ".metadata_never_index" "boot_out.txt" "settings.toml")

check "the pretend drive starts with the OS files tracked" tracked "System Volume Information"

# Put the script on the drive the way the first run does -- by hand, not
# by a pull.  Using the working tree's copy rather than origin's means a
# change being worked on is what gets tested.
cp "$ROOT/update.sh" update.sh

check "it runs cleanly" bash update.sh --branch "$BRANCH"

for path in "${ARTEFACTS[@]}"; do
    check "left alone on disk: $path" test -e "$path"
done

checkn "and none of them is tracked any more" any_artefact_tracked
check "the drive is on the latest commit" \
    same "$(git rev-parse HEAD)" "$(git rev-parse "origin/$BRANCH")"
check "the board's own files are there" test -f www/index.html.gz
check "and so is the firmware" test -f code.py
check "and the password hashing" test -f pwhash.py
check "the worktree is clean" clean_tree

# The run above replaced update.sh underneath the shell reading it.
check "the script survived rewriting itself" grep -q TREE_UPDATE_COPY update.sh

bash update.sh --branch "$BRANCH" 2>&1 | grep -q "Already up to date"
if [ "${PIPESTATUS[1]:-1}" = "0" ]; then printf 'PASS %s\n' "running it again does nothing"
else printf 'FAIL %s\n' "running it again does nothing"; FAILED=$((FAILED + 1)); fi

# Settings the board wrote must never be swept away.
echo '{"turns": 9}' > config.json
echo "# edited" >> code.py
checkn "a local edit stops the update" bash update.sh --branch "$BRANCH"
check "and nothing was changed behind your back" grep -q edited code.py

check "--force succeeds" bash update.sh --branch "$BRANCH" --force
checkn "--force discards the edit" grep -q edited code.py
check "--force keeps your saved settings" same "$(cat config.json)" '{"turns": 9}' 

# --------------------------------------------------------------------------
# Files the operating system writes must be ignored, and must survive an
# update.  These are the ones that actually turn up on a drive that has been
# plugged into all three systems.
# --------------------------------------------------------------------------
cd "$WORK/drive"

OS_FILES=(
    ".DS_Store"
    "._resourcefork"
    ".Spotlight-V100/store.db"
    ".DocumentRevisions-V100/db"
    ".com.apple.timemachine.donotpresent"
    ".TemporaryItems/folders"
    "System Volume Information/WPSettings.dat"
    "Thumbs.db"
    "desktop.ini"
    "\$RECYCLE.BIN/desktop.ini"
    ".Trash-1000"
    ".directory"
    "boot_out.txt"
    "settings.toml"
    "config.json"
)

for path in "${OS_FILES[@]}"; do
    mkdir -p "$(dirname "$path")" 2>/dev/null || true
    printf 'written by the operating system\n' > "$path"
done

echo
for path in "${OS_FILES[@]}"; do
    check "git ignores $path" git check-ignore -q -- "$path"
done

checkn "so none of them shows up as untracked" \
    sh -c 'git status --porcelain | grep -qv "^$"'

# An update must leave every one of them alone.
check "an update still runs with all of them present" \
    bash update.sh --branch "$BRANCH" --force

for path in "${OS_FILES[@]}"; do
    check "survived the update: $path" test -e "$path"
done

# --------------------------------------------------------------------------
# A checkout on Windows must not rewrite the shell script with CRLF, which
# makes bash fail on its first line.
# --------------------------------------------------------------------------
echo
git clone --quiet -c core.autocrlf=true "$WORK/origin.git" "$WORK/windows"
cd "$WORK/windows"
git checkout --quiet "$BRANCH" 2>/dev/null || true

checkn "a Windows checkout leaves update.sh with LF endings" \
    grep -q $'\r' update.sh
check "so the script still runs there" bash update.sh --help
checkn "and code.py is not rewritten either" grep -q $'\r' code.py

# The launcher cmd.exe runs has to go the other way: a batch file with Unix
# line endings can be mis-parsed, so it must arrive with CRLF on every
# machine, not only on Windows.
check "update.bat is there for Windows" test -f update.bat
check "and arrives with CRLF, as cmd.exe needs" grep -q $'\r' update.bat
check "and hands over to update.sh" grep -q "update.sh" update.bat
check "rather than carrying its own copy of the logic" \
    sh -c '! grep -qi "git pull\|git reset\|git fetch" update.bat'
check "it runs the script by a relative name, which bash can resolve" \
    grep -q '"%BASH%" update.sh' update.bat
check "after moving to the drive it sits on" grep -q 'cd /d "%~dp0"' update.bat

# ...and that is also how the shell script gets invoked, so check it works
# called that way from the drive's own directory.
check "update.sh works when run by its bare name" bash update.sh --help
check "the built page survives as valid gzip" gzip -t www/index.html.gz
check "byte for byte" cmp -s www/index.html.gz "$ROOT/www/index.html.gz"

# The guest card is a .docx, which is a zip -- one CRLF rewrite anywhere in
# it and Word will not open the file at all.  The same hazard as the gzipped
# page, so the same check: it has to survive a checkout on a machine whose
# git converts line endings.
for doc in *.docx; do
    [ -e "$doc" ] || continue
    check "$doc survives as a valid zip" \
        python3 -c 'import sys,zipfile; sys.exit(0 if zipfile.ZipFile(sys.argv[1]).testzip() is None else 1)' "$doc"
    check "$doc byte for byte" cmp -s "$doc" "$ROOT/$doc"
done

# --------------------------------------------------------------------------
# The from-scratch bootstrap in the README
#
# Taken out of README.md and run, rather than copied here, so the two
# cannot drift: a command in a README that nobody runs stops being true.
# The mount is the one part that cannot be exercised -- there is no D: and
# no drvfs here -- so that line alone is swapped for `true`.
# --------------------------------------------------------------------------
BOOTSTRAP="$(awk '/^<!-- bootstrap:/{found=1; next} found && /^```sh$/{inblock=1; next} inblock && /^```$/{exit} inblock' "$ROOT/README.md")"

if [ -z "$BOOTSTRAP" ]; then
    printf 'FAIL %s\n' "the README still has a bootstrap command to run"
    FAILED=$((FAILED + 1))
else
    printf 'PASS %s\n' "the README still has a bootstrap command to run"
    mkdir -p "$WORK/fresh"
    # a drive as CircuitPython and Windows leave it: never empty, which is
    # the whole reason the command cannot simply `git clone` into it
    printf 'Adafruit CircuitPython 10.3.1\n' > "$WORK/fresh/boot_out.txt"
    mkdir -p "$WORK/fresh/System Volume Information"

    recipe="$(printf '%s\n' "$BOOTSTRAP" \
        | sed "s|^sudo mkdir .*|true \\\\|" \
        | sed "s|https://github.com/Jacob-Levy1/Christmas-Lights.git|file://$WORK/origin.git|" \
        | sed "s|/tmp/tree-clone|$WORK/tree-clone|g" \
        | sed "s|/mnt/d|$WORK/fresh|g" \
        | sed "s|checkout -f main|checkout -f $BRANCH|")"

    bootstrap_said="$(bash -c "$recipe" 2>&1 || echo "BOOTSTRAP-FAILED")"
    case "$bootstrap_said" in
        *BOOTSTRAP-FAILED*)
            printf 'FAIL %s\n' "the bootstrap command runs"
            printf '     said: %s\n' "$(printf '%s' "$bootstrap_said" | tr '\n' ' ' | cut -c1-160)"
            FAILED=$((FAILED + 1)) ;;
        *) printf 'PASS %s\n' "the bootstrap command runs" ;;
    esac

    check "it puts the firmware on the drive" test -f "$WORK/fresh/code.py"
    check "and the built page" test -f "$WORK/fresh/www/index.html.gz"
    check "and the driver" test -f "$WORK/fresh/lib/neopixel.mpy"
    check "and update.sh, for next time" test -f "$WORK/fresh/update.sh"
    checkn "but not the web app's sources" test -d "$WORK/fresh/src"
    checkn "nor the tools" test -d "$WORK/fresh/tools"
    checkn "nor the README" test -f "$WORK/fresh/README.md"
    check "it leaves the board's own files alone" test -f "$WORK/fresh/boot_out.txt"
    check "and Windows'" test -d "$WORK/fresh/System Volume Information"

    # The point of the exercise: a drive nobody has touched must not look
    # edited, or update.sh refuses to run on it.
    check "the drive is clean straight after" \
        sh -c 'cd "$1" && [ -z "$(git status --porcelain --untracked-files=no)" ]' _ "$WORK/fresh"
    check "and update.sh will run there" \
        sh -c 'cd "$1" && bash update.sh --help >/dev/null' _ "$WORK/fresh"
fi

cd "$WORK/drive"

# --------------------------------------------------------------------------
# A checkout carrying a Windows worktree path
#
# Git for Windows can leave core.worktree = D:/ in .git/config.  No other
# git can chdir there, so every command on the drive fails with
#
#     fatal: cannot chdir to 'D:/': No such file or directory
#
# and update.sh, which only asked whether git succeeded, called the drive
# "not a git repository" -- true of nothing, and no help at all.
# --------------------------------------------------------------------------
git clone --quiet "$WORK/origin.git" "$WORK/wintree" 2>/dev/null
cp "$ROOT/update.sh" "$WORK/wintree/update.sh"
git -C "$WORK/wintree" config core.worktree 'D:/'
said="$(cd "$WORK/wintree" && bash update.sh --branch "$BRANCH" 2>&1 || true)"

case "$said" in
    *core.worktree*) printf 'PASS %s\n' "a Windows worktree path is named" ;;
    *) printf 'FAIL %s\n' "a Windows worktree path is named"
       printf '     said: %s\n' "$(printf '%s' "$said" | tr '\n' ' ' | cut -c1-140)"
       FAILED=$((FAILED + 1)) ;;
esac
case "$said" in
    *"cannot chdir"*) printf 'PASS %s\n' "and git's own words are kept" ;;
    *) printf 'FAIL %s\n' "and git's own words are kept"; FAILED=$((FAILED + 1)) ;;
esac
case "$said" in
    *"is not a git repository"*)
        printf 'FAIL %s\n' "and it is not called a non-repository"
        FAILED=$((FAILED + 1)) ;;
    *) printf 'PASS %s\n' "and it is not called a non-repository" ;;
esac

# The cure the message gives has to be one that actually works: a plain
# `git config --unset` cannot run, because git will not start.
( cd "$WORK/wintree" && git --work-tree=. config --unset core.worktree ) 2>/dev/null
check "and the cure it names works" \
    sh -c 'cd "$1" && git rev-parse --git-dir >/dev/null' _ "$WORK/wintree"

cd "$WORK/drive"

# --------------------------------------------------------------------------
# A drive that cannot be written to
#
# The failure this guards against, reported from a real drive:
#
#     == Fetching
#     error: cannot open '.git/FETCH_HEAD': Permission denied
#     !! Could not reach GitHub. Is this machine online?
#
# The machine was online.  Git writes FETCH_HEAD before anything else, so a
# drive that is read-only to this user fails at the fetch, and the script
# blamed the network -- sending you off to check your wifi when the answer
# was to press RESET on the Pico, or to mount the drive as yourself.
#
# Root ignores file permissions, so this has to run as somebody else.
# --------------------------------------------------------------------------
if command -v setpriv >/dev/null 2>&1 && [ "$(id -u)" = "0" ]; then
    git clone --quiet "$WORK/origin.git" "$WORK/readonly" 2>/dev/null
    cp "$ROOT/update.sh" "$WORK/readonly/update.sh"
    chmod -R a-w "$WORK/readonly"
    # ...but it still has to be reachable: mktemp -d is private to its owner,
    # so without this the other user cannot even cd into the drive.
    chmod a+rx "$WORK" "$WORK/readonly"

    # git refuses a repository owned by another user, which is an artefact of
    # testing this as somebody else -- on a real drive you own it.
    said="$(cd "$WORK/readonly" && setpriv --reuid=65534 --regid=65534 --clear-groups \
        env TMPDIR=/tmp GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory \
            GIT_CONFIG_VALUE_0='*' \
        bash update.sh --branch "$BRANCH" 2>&1 || true)"

    case "$said" in
        *"read-only from here"*) printf 'PASS %s\n' "a read-only drive is named as such" ;;
        *) printf 'FAIL %s\n' "a read-only drive is named as such"
           printf '     said: %s\n' "$(printf '%s' "$said" | tr '\n' ' ' | cut -c1-160)"
           FAILED=$((FAILED + 1)) ;;
    esac

    case "$said" in
        *"Is this machine online"*)
            printf 'FAIL %s\n' "and the network is not blamed for it"
            FAILED=$((FAILED + 1)) ;;
        *) printf 'PASS %s\n' "and the network is not blamed for it" ;;
    esac

    # The cure has to be the one that works on this hardware: a Pico has no
    # reset button, and the strip's own 5 V supply can keep the board alive
    # with the USB lead out, so "unplug it" alone is not enough.
    case "$said" in
        *"into the computer first"*)
            printf 'PASS %s\n' "and it says what actually works" ;;
        *) printf 'FAIL %s\n' "and it says what actually works"; FAILED=$((FAILED + 1)) ;;
    esac
    case "$said" in
        *"reset button"*) printf 'PASS %s\n' "and does not invent a reset button" ;;
        *) printf 'FAIL %s\n' "and does not invent a reset button"; FAILED=$((FAILED + 1)) ;;
    esac

    chmod -R u+w "$WORK/readonly"
else
    printf 'SKIP %s (needs setpriv and root to drop to)\n' "the read-only drive checks"
fi

cd "$WORK/drive"

# A checkout that converts nothing must come out the same way.
git clone --quiet -c core.autocrlf=false "$WORK/origin.git" "$WORK/plain"
cd "$WORK/plain"
git checkout --quiet "$BRANCH" 2>/dev/null || true
checkn "with autocrlf off, update.sh is still LF" grep -q $'\r' update.sh
check "with autocrlf off, update.bat is still CRLF" grep -q $'\r' update.bat

cd "$ROOT"
echo
if [ "$FAILED" -ne 0 ]; then echo "$FAILED FAILURES"; exit 1; fi
echo "all update-script checks passed"
