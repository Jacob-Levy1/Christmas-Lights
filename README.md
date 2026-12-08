# Christmas tree lights

One LED strip wrapped in a spiral around a tree, driven by a Raspberry Pi
Pico 2 W running CircuitPython.

* **Nobody connected** — the tree runs an idle pattern on its own.
* **Phone connected** — the phone takes over and pushes frames: games,
  finger painting, photos.
* **Admin tab** — tree shape, per-loop front calibration, brightness,
  wifi.

Stop playing and the idle show comes back on its own after a few seconds.

```
   ┌─ phone / browser ──────────────┐        ┌─ Pico 2 W ──────────────┐
   │ games, drawing, photo mapping  │ frames │ geometry + calibration  │
   │ (all the per-pixel maths)      ├───────►│ idle patterns           │
   │                                │◄───────┤ 300 WS2812 pixels       │
   └────────────────────────────────┘ mirror └─────────────────────────┘
```

The browser does the heavy per-pixel work and posts a finished frame; the
board keeps the geometry, the calibration and the idle animations. That
split is what makes the games smooth on a microcontroller, and it means the
tree still does something pretty when no one is holding a phone.

## Updating the tree

Plug the Pico in and run the one for your computer, from the CIRCUITPY
drive itself:

| | |
| --- | --- |
| **Windows** | double-click **`update.bat`** |
| **macOS, Linux** | `bash update.sh` |

That is all it needs. It brings the drive in line with `main`, and it is
safe to run as often as you like — when there is nothing new it says so and
stops.

`update.bat` is only a launcher: it finds the bash that comes with Git for
Windows and hands over to `update.sh`, so there is one copy of the logic
rather than two that can drift apart. If you cloned this repository on that
machine you already have that bash. You can equally open Git Bash yourself
and run `bash update.sh`.

On macOS and Linux, run it with `bash update.sh` rather than `./update.sh`:
CIRCUITPY is a FAT volume and cannot record the executable bit.

**The first time**, the scripts are not on your drive yet, so fetch and run
in one go:

```sh
git fetch origin && git show origin/main:update.sh > update.sh.new \
  && mv update.sh.new update.sh && bash update.sh
```

(The detour through `update.sh.new` is not fussiness. A shell truncates
the file on the right of `>` *before* running the command on the left, so
writing straight to `update.sh` empties it the moment anything goes
wrong — leaving you with no updater at all, at exactly the moment you
needed one.)

On Windows, run that in Git Bash; it brings `update.bat` down with
everything else, and from then on you can just double-click it.

### From nothing at all

After reflashing CircuitPython the drive is bare: no `update.sh` on it to
run, and nothing to fetch with. One command, pasted into WSL, mounts the
drive and puts the tree on it from scratch:

<!-- bootstrap: tools/test_update.sh runs this very block, so keep it runnable -->
```sh
sudo mkdir -p /mnt/d && { mountpoint -q /mnt/d || sudo mount -t drvfs D: /mnt/d -o metadata,uid=$(id -u),gid=$(id -g); } \
  && rm -rf /tmp/tree-clone \
  && git clone --no-checkout --depth 1 https://github.com/Jacob-Levy1/Christmas-Lights.git /tmp/tree-clone \
  && rm -rf /mnt/d/.git && mv /tmp/tree-clone/.git /mnt/d/ && rm -rf /tmp/tree-clone \
  && cd /mnt/d \
  && git config core.fileMode false \
  && git sparse-checkout set --no-cone '/*' '!/src/' '!/tools/' '!/README.md' '!*.docx' \
  && git checkout -f main \
  && git status --short && echo "drive ready"
```

It leaves you standing on the drive, with a clean checkout, ready for
`bash update.sh` from then on. Change `D:` and `/mnt/d` if your drive took
another letter. It deletes any `.git` already on the drive — that is what
“from scratch” means, and nothing of yours lives there.

Why it is shaped that way, line by line:

* **The clone goes somewhere else first.** `git clone` refuses a directory
  that is not empty, and CIRCUITPY never is: the board writes `boot_out.txt`
  the moment it starts, and Windows adds `System Volume Information`. So the
  history is cloned to `/tmp`, its `.git` is moved onto the drive, and the
  checkout happens over whatever is already sitting there.
* **`--depth 1`** keeps the history out. The whole past of this repository
  is about 1.4 MB of `.git`, which is four times the files themselves and
  more than the board can spare; one commit's worth is about 400 KB.
  Updates still work — `update.sh` fetches and resets as usual, and the
  drive stays shallow.
* **`sparse-checkout`** leaves off what the board has no use for: `src/`
  (the web app's sources — the board serves only the built `www/`
  bundle), `tools/` (the simulator and the test suites), this README, and
  the guest card. That halves what lands on the drive, and the excluded
  paths stay excluded through every later update.
* **`core.fileMode false`** because FAT cannot record the executable bit,
  so without it git reports files as modified that nobody has touched.

Everything the board actually runs is still there: `code.py`, the rest of
the firmware, `lib/`, the built page, and `update.sh` itself. If you want
the full repository — to change the web app, or run the tests — clone it
somewhere on your own disk and work there, not on the drive.

### From WSL

Windows drives are not always mounted inside WSL, and a removable one
usually is not. `wsl-mount.sh` mounts it and puts you in it:

```sh
source wsl-mount.sh        # D: -> /mnt/d, then cd there
source wsl-mount.sh e      # a different drive letter
```

**`source` it, do not run it.** A script you run gets its own shell, so its
`cd` dies with it and you end up back where you started; `source` runs it in
the shell you are sitting in. (`. wsl-mount.sh` is the same thing, shorter.)
Run it the wrong way and it tells you so rather than leaving you puzzled.

Mounting needs `sudo`, so it may ask for your password. Once you are on the
drive, `bash update.sh` works as it does anywhere else.

Chicken and egg: the script lives on the drive it mounts, so the first time
you cannot reach it. Copy it to your home directory once —

```sh
cp /mnt/d/wsl-mount.sh ~/wsl-mount.sh
```

— and after that `source ~/wsl-mount.sh` works from wherever you happen to
be, including before the drive is mounted.

What it does beyond `git pull`:

* **Leaves the operating system's own files alone.** macOS, Windows and
  Linux each write bookkeeping onto a removable volume, and a drive cloned
  before those were untracked still has git watching them. A plain `git
  pull` therefore tries to delete `System Volume Information`, which
  Windows refuses, leaving the pull half-done. The script takes them out of
  git first and never touches the files themselves.
* **Keeps your settings.** `config.json` holds what you saved in Admin and
  is never tracked, so an update cannot sweep it away — not even with
  `--force`.
* **Refuses to run over your edits.** If you have changed a tracked file on
  the drive it stops and shows you what; `bash update.sh --force` discards
  those edits and continues.
* **Checks what landed**, and warns if `src/` is newer than the built page.
* **Survives replacing itself**, which it does on most runs, by working
  from a copy taken before anything is fetched.
* **Says when the drive is read-only**, rather than blaming the network.
  Git writes `.git/FETCH_HEAD` before anything else, so a drive this
  machine cannot write to fails at the fetch — which looks exactly like
  being offline. See below.

`bash tools/test_update.sh` exercises all of that against a pretend drive,
starting from a clone old enough to still track the operating system's
files.

### “Could not reach GitHub” when you are plainly online

If the update stops at **Fetching** with `Permission denied`, the drive is
read-only to you and GitHub never came into it. Two causes between them
cover almost every case:

**CircuitPython still has the flash.** The board and the computer cannot
both write to it, so whoever has it at boot keeps it. `boot.py` hands it to
the computer when it sees a USB host, but that decision is made *at boot* —
so a tree that was running on a battery or a charger and then got plugged
into the computer afterwards still holds the filesystem, and the computer
only gets to read it.

The cure is to make it boot again with the computer attached, and that is
fiddlier than it sounds. **A Pico has no reset button** — only BOOTSEL —
and pulling the USB lead may not power it down either, because the strip
runs from its own 5 V supply with its ground tied to the Pico's, which can
keep the board alive on its own. So take *both* away: USB out, strip supply
off, wait for the lights to die, then plug the USB into the computer first,
before any other power. The drive should now be writable.

**In WSL, the drive is mounted by root.** Mount it as yourself instead:

```sh
sudo mount -t drvfs D: /mnt/d -o metadata,uid=$(id -u),gid=$(id -g)
```

or, once you are on the drive, `source wsl-mount.sh`, which passes those
options for you.

The third possibility is simply that the volume is write-protected by the
operating system, which the script also says.

### “cannot chdir to 'D:/'”, or “not a git repository”

A checkout made by **Git for Windows** can carry a Windows worktree path
in `.git/config`. No other git can follow it, so the same drive that works
from Git Bash fails from WSL or Linux with:

```
fatal: cannot chdir to 'D:/': No such file or directory
```

Every git command on the drive fails that way, `update.sh` included — and
because its check only asked whether git *succeeded*, it used to report
the far less helpful “not a git repository”. Clear the setting:

```sh
cd /mnt/d && git --work-tree=. config --unset core.worktree
```

Nothing on the drive changes: the checkout *is* the drive, which is where
git looks when nothing tells it otherwise. Note that a plain `git config
--unset core.worktree` will not work — git cannot start at all until the
setting is gone, and `--work-tree` is what lets it run long enough to
remove it.

### The drive's own files

Two files keep git out of the operating system's way, and both matter
because this repository is checked out *onto* the drive rather than into a
working copy somewhere safe.

`.gitignore` lists everything the three operating systems write to a
removable volume — `System Volume Information`, `.Spotlight-V100`,
`.fseventsd`, `.Trashes`, `$RECYCLE.BIN`, `Thumbs.db`, `.DS_Store` and the
rest — plus the files the board itself writes: `config.json` (your saved
settings), `boot_out.txt` and `settings.toml`. None of them is tracked, so
no update can delete them. `update.sh` then checks, before and after, that
nothing in that list is about to go or has gone.

`.gitattributes` forces every text file to check out with LF endings — bar
`update.bat`, which is pinned to CRLF, because cmd.exe can mis-parse a
batch file with Unix endings.
Without it, Git for Windows — which sets `core.autocrlf=true` by default —
rewrites them with CRLF, and `bash update.sh` fails on its first line with
`$'\r': command not found`. It also marks `www/index.html.gz` and
`lib/neopixel.mpy` as binary rather than leaving git to guess: one is a
gzip stream and the other compiled bytecode, and neither survives being
treated as text.

The test suite covers both: it writes fifteen of those operating-system
files onto a pretend drive and checks each is ignored and still there after
an update, then clones the repository the way Git for Windows would and
checks the script still runs and the gzipped page is byte-identical.

## Joining the tree

Join the hotspot and your phone offers to open the tree straight away, the
way hotel wifi does. If it doesn't, open any address at all — `example.com`,
anything you like — and you land on the tree.

That works because the board answers every name lookup with its own address
and sends every unknown URL back to its own page. The board's access point
already tells each phone "I am your DNS server", so no setting is needed at
either end.

Once a phone has seen the tree, the board starts telling it the network is
fine. Without that, a phone keeps warning about there being no internet and
Android offers to drop back to mobile data, which would take it off the
tree. Browsing anywhere still lands on the tree; only the handful of URLs
phones use to test their connection get the reassuring answer.

**The pop-up is a cut-down browser.** On iOS it has no file picker, so the
Photo tab won't work there, and it forgets things like Simon's high score.
It is the quickest way in; for playing properly, open `http://tree.local`
in Safari or Chrome.

This only ever runs on the tree's own hotspot. With the tree joined to your
home wifi it stays off — hijacking name lookups on somebody's own network
would be plain wrong — and guests reach it at its address instead. Turn it
off entirely under **Admin → Wifi → Captive portal**.

## Quiet hours

The tree turns itself off overnight — **22:00 to 06:00** out of the box,
changeable under **Admin › Quiet hours**, or switch it off entirely.

It only stops the tree running its own show. Open the app and play, or
press the buttons, and the lights come on as usual; when you stop, it goes
dark again rather than returning to the idle show.

**The board has no clock of its own.** There is no battery-backed clock on
a Pico, so on power-up it has no idea what time it is. It is told by
whichever browser opens the page — including the captive-portal pop-up —
so the first phone to connect after a power cut puts it right without
anyone thinking about it. Until something does, quiet hours are not
applied: a tree dark all evening because it thinks it is three in the
morning would be far worse than one left on.

Anyone can tell the tree the time, since it cannot know on its own and the
point is that it happens by itself. *When* it sleeps is behind the admin
login. An open page keeps the clock in step, so setting it by hand only
sticks once every browser has gone.

## Signing in

The tree's **setup** is behind a login; playing is not. Anyone on the
network can open the page, play the games, draw, and change the idle
pattern. Changing the tree's shape, calibration, hardware, wifi or the
password needs the admin email and password.

The password was generated when this was set up and is **not** in this
repository. Change it under **Admin → Change the password**; the new one is
salted, stretched and stored as a hash, and every other device is signed
out.

> **What this does and does not protect.** The board speaks plain HTTP over
> its own hotspot, so the wifi password is the real boundary. Signing in
> stops a guest reshaping your tree; it is not protection against someone
> already on the network who is watching the traffic. Accordingly: the wifi
> passwords and the password hash are never sent to a client that has not
> signed in, failed logins are rate-limited, the session cookie is HttpOnly
> and `SameSite=Strict`, and the board serves exactly one file — there is no
> directory to walk.

## Getting it running

1. Copy everything in this repository onto the `CIRCUITPY` drive — this
   repository *is* the drive's contents.
2. Wire the strip's data line to **GP0**, ground to **GND**, and power the
   strip from its own 5 V supply with its ground tied to the Pico's.
3. Eject the drive and power the board from a charger or battery.
4. On your phone, join the wifi network **ChristmasTree** (password
   `jingle123`) and open <http://192.168.4.1/>.

Change the hotspot name and password, or join your home wifi instead, in
**Admin → Wifi**. After a wifi or pin change, press **Restart tree**.

> Settings are saved to `config.json` on the board's own flash, which
> CircuitPython can only write to when a computer is *not* holding the
> `CIRCUITPY` drive (`boot.py` handles the switch). Plugged into a laptop,
> changes still apply but are not saved, and the app says so.

## Telling it about your tree

Go to **Admin**.

**Rotations around the tree** is the only number you really have to get
right: count how many times the strip goes round. It starts at **6**, which
is about what a 300-light reel gives you on a normal indoor tree. The board shares the
pixels out between those loops, giving the lower loops more pixels than the
higher ones, because the tree is a cone — **Top width** sets how much
narrower the top is. The little bar chart shows the resulting loop lengths.

Admin's sliders do not apply as you drag them. Changing one shows the new
value with an **OK / Cancel** bar, so knocking a slider by accident cannot
quietly rebuild the geometry. (The sliders on the Patterns tab *are* live —
speed and brightness are meant to be felt as you move them, and nothing
there is destructive.)

Two more controls for a tree the maths does not quite describe:

* **Lead-in pixels** — how many pixels sit between the controller and the
  first loop. They are kept dark and left out of the loops entirely.

Every field in Admin waits for an **OK** before it applies, including the
pixel count, and nothing in the background will overwrite a value you are
part way through entering. If the levels do not reach the end of the strip —
after adding a second reel to a tree whose level lengths were set by hand,
say — Admin says how many pixels are sitting dark and what to press.
* **± pixel** — tap a bar in the chart to pick a level, then move pixels
  between it and the next one up until the lengths match what you actually
  wrapped. **Auto** goes back to deriving them from the cone shape. Changing
  the rotation count drops a manual set, since it can no longer be mapped.

### Raw setup

Faster than the sliders if you already know your tree: type the height, then
the LED count for each level. Level **0 is the bottom**.

```
0 20l, 1 17l, 2 15l
```

Several ways of writing it all work:

```
0 20l, 1 17l, 2 15l     level number then count
0: 20                   one per line, colon or equals
1: 17
20, 17, 15              just the counts, bottom level first
20 17 15                spaces instead of commas
lead-in 12              pixels before the first loop
# anything after a hash is a comment
```

Levels may be given out of order, and bare counts fill the gaps between
numbered ones. The box tells you what it would do before it does it — how
many levels, how many pixels, how many spare — and **Apply** stays disabled
until it makes sense. Nothing is applied while you type.

**The counts do not have to use the whole strip.** Anything past the last
level is spare and stays dark, as does the lead-in, so a 300-pixel strip can
happily describe a 52-pixel tree while you are testing. **Load current**
fills the box from the live settings, and **Even** divides the strip equally
between the levels.

### Centring each loop on the front

The strip is a spiral, so each loop starts at a different angle. Without
telling the board where "the front" is on every loop, a picture would shear
sideways as it climbs.

Under **Centre each loop on the front** one pixel lights up. Slide until it
is pointing straight at the front of the tree, press **Save front**, and the
wizard moves on to the next loop. Do them all, or do a handful and press
**Fill in the rest** — hand-wrapped strips drift gradually, so the loops in
between can be interpolated from the ones you set.

Then press **Front line** under *Check it*: it lights one pixel per loop,
all at the front. When the calibration is right they form a straight
vertical line up the front of the tree. **Quadrants** paints front red,
right green, back blue and left yellow, which is the quickest way to see
whether `Winds clockwise` is the right way round.

The calibration survives a change to the rotation count — the angles are
re-interpolated onto the new loops — but it is worth re-checking the front
line afterwards.

## What you can do with it

The tabs are in the order you reach for them: **Patterns** opens first,
because that is what the tree does when nobody is playing with it.

| Tab | What it does |
| --- | --- |
| **Patterns** | Pick and tune the idle show |
| **Draw** | Paint light by light, on the tree unwrapped |
| **Photo** | Put a picture on the tree |
| **Play** | Snake, Dodge, Simon |
| **Admin** | Shape, calibration, hardware, wifi |

The tree drawing at the top of the page is live: while you are playing it
shows what you are sending, and the rest of the time it mirrors whatever the
board is doing by itself. Under it, a line always says what is on the tree
right now — *Idle show · Snowfall*, *🐍 Snake · you are driving*, *Setup
pattern*, *Lights off* — and flares briefly whenever that changes, so a
switch is something you see rather than something you work out.

### Snake

The tree is treated as a cylinder of cells, one row per loop. **▲** and
**▼** jump a whole layer. **◀** and **▶** go round the tree — and when you
pass the front you climb to the next layer, the same way the strip itself
does. Set `Snake stays on its ring` in **Admin → Games** if you would rather
it wrapped on the spot.

Three difficulties, picked on the Play tab:

| | Top and bottom | Your own tail | Speed |
| --- | --- | --- | --- |
| **Gentle** (default) | wrap round | you can cross it | slow |
| **Normal** | wrap round | ends the game | medium |
| **Hard** | are walls | ends the game | quick |

So out of the box there are no walls at all — run off the top of the tree
and you come back on at the bottom. The setting is saved on the board, and
the board's own Snake (the one the buttons play) uses the same rules.

You can also swipe on the tree picture instead of using the pad, and use the
arrow keys on a laptop.

### Drawing

The drawing surface *is* the strip: the tree unwrapped, one square per
light, one row per loop, the front of the tree down the middle and the rows
narrowing towards the top the way the real loops do. Touch a square and
exactly that light comes on — nothing is sampled, scaled or smoothed, so
what you draw is what the tree shows. The brush is measured in lights, from
one upwards.

A whole tree across a phone leaves the squares about nine pixels wide, so
it opens zoomed in — around twenty-six pixels a square — and centred on the
front of the tree. **Zoom** changes that, **Whole tree** fits it all back on
screen, and **✋ Move** lets you drag the view about without drawing on it.

### Photos

Pictures go through the same grid: the photo is reduced to one colour per
light and you see those colours, at that resolution. A few hundred lights
is a very small screen, and it is more useful to see that honestly than to
admire a full-resolution preview of something the tree cannot show. Bold,
high-contrast pictures work far better than detailed ones. Two ways to map
one:

* **Front** (default) projects the picture onto the half of the tree facing
  you, *corrected for the cone*: a pixel's horizontal position on screen is
  `radius × sin(angle)`, not the angle itself, so the picture is not
  stretched at the edges and still reads as itself when you stand in front
  of the tree. The back of the tree gets a dim wash of the same colours.
* **Wrap** wraps the picture the whole way round, for patterns and
  gradients rather than pictures of things.

The **Spin** slider rotates the picture around the tree continuously, and
**Turn** nudges where it starts.

### Physical buttons (optional)

Bluetooth is not an option here: the Pico 2 W's radio has BLE silicon, but
CircuitPython does not expose it — the `_bleio` docs say Pico W boards
support BLE only through an *external* AirLift co-processor, and the
[feature request](https://github.com/adafruit/circuitpython/issues/7693) has
been open and unassigned since 2023. Five wired buttons do the same job with
no extra library and nothing to pair or charge.

Wire each momentary switch between its pin and **ground** — the internal
pull-ups mean no resistors. The defaults are GP2–GP6, changeable in
**Admin → Buttons**, which also reports any pin it could not claim.

| | While the tree runs its own show | While a phone is playing |
| --- | --- | --- |
| **◀ ▶** | previous / next idle pattern | controller for the phone's game |
| **▲ ▼** | brightness down / up | controller for the phone's game |
| **select** | start Snake on the tree | the game's action button |
| **hold select** | leave the game / all off | — |

So the buttons work two ways. On their own they drive the board directly,
including a full game of Snake with no phone involved — the on-board game
uses the same grid as the browser's, built by `Geometry.build_grid()`, so
the two behave identically. When a phone *is* driving, the presses are
queued and the web app collects them from `/api/input`, which turns the
buttons into a handheld controller for the phone's games.

Pattern and brightness changes made with the buttons are written to flash
about twenty seconds after the last press, so holding a direction does not
wear the filesystem out.

Directions auto-repeat when held; `select` does not, so a hold is always a
distinct gesture.

### Idle patterns

Sixteen of them: Rainbow Spiral, Candy Cane, Twinkle Stars, Snowfall,
Fireplace, Rising Rings, Spiral Comet, Meteor Shower, Plasma, Aurora,
Breathe, Spiral Wipe, Ring Chase, Classic String, Warm Glow and Solid.
Speed, brightness and palette are adjustable, and *Cycle through patterns*
rotates them on a timer.

These run on the board, so they keep going once you close the page.

## How the page is served

The Pico answers one HTTP request at a time and renders nothing while it is
doing so, so a page made of six files meant six round trips with the lights
frozen in between. `tools/build.py` inlines the stylesheet and every script
into one document and gzips it, so opening the app is **one request of about
30 kB**; everything after that is an API call. An ETag means a browser that
has been here before gets a 304 of a couple of hundred bytes instead.

**Edit `src/`, then run `python3 tools/build.py`.** The board only ever
serves `www/index.html.gz`, so a change you have not built is a change the
tree will not show.

## Files

| File | What it is |
| --- | --- |
| `code.py` | Boot, wifi, HTTP API, main loop |
| `pwhash.py` | Salted password hashing (native hashlib, or a bundled pure-Python SHA-256) |
| `captive.py` | The captive portal: a DNS server, and the answers phones look for |
| `src/` | Web app sources — edit these |
| `www/index.html.gz` | The built page, the only file the board serves |
| `tree.py` | Config, the geometry model (per-pixel angle/height tables) and the game grid |
| `config.json` | Written by the board; `loop_counts` is the level lengths, bottom first |
| `patterns.py` | The idle animations |
| `buttons.py` | Debounced reader for the optional GPIO buttons |
| `snake.py` | Snake played on the board itself, with the buttons |
| `boot.py` | Makes the flash writable when no computer is attached |
| `update.sh` | Updates the drive from GitHub |
| `update.bat` | The same, for Windows: finds Git Bash and runs `update.sh` |
| `wsl-mount.sh` | Mounts the drive into WSL and drops you into it (`source` it) |
| `.gitignore` | Keeps the operating system's files out of git |
| `.gitattributes` | LF line endings everywhere; marks the binaries as binary |
| `tools/simulator.py` | Runs the whole web app on a laptop, no hardware |
| `tools/test_firmware.py` | Tests `code.py` against mock hardware |

### When the tree looks dark but the page looks fine

The preview draws the frame the *page* built, so it is right whatever the
board does. If the strip disagrees, check **how much of it is set up as
being on the tree**: `Admin › Tree shape` lists the level lengths, and the
line under the preview says so on every tab when they do not reach the end
of the strip.

This is easy to land in. Describe a tree with the raw setup —
`0 20l, 1 17l, 2 15l` — and then add a second reel by setting 600 pixels:
the levels still add up to 52, so the board blanks the other 548 and the
tree is 91 % dark, while the preview draws those 52 across the whole canvas
and looks perfectly healthy. Press **Auto** under the loop map, or redo the
raw setup, to spread the whole strip over the tree.

`tools/test_strip.js` guards the other half of this: that the page never
lights a pixel the board is going to blank.

The other way to land here is a frame the board will not take. The page
sends the whole tree as one POST — 1800 bytes on a 600-light tree, which a
phone puts on the wire as several TCP segments. The board's HTTP server
runs a quarter-second socket timeout so that a phone which opens a
connection and then stalls cannot freeze the tree, and the stock read loop
treats *any* timeout as the end of the body — so an ordinary quarter-second
gap mid-frame truncated it, the board rejected it as a bad frame, and since
`fetch` does not throw on a 400 the page went on animating its own preview
while the tree ran its idle show. Both halves are fixed: the board waits
through a quiet moment for the rest of the body, and keeps the old picture
rather than blanking what a short frame did not mention; and the page now
reads the reply, so when frames are being refused the line under the
preview says **“the tree is not taking frames”** rather than nothing at
all.

### Developing without the tree

```sh
python3 tools/build.py          # bundle the web app
python3 tools/simulator.py      # http://localhost:8080/
python3 tools/test_firmware.py  # checks the real code.py
bash tools/test_update.sh       # checks update.sh against a pretend drive

# and, with the simulator running and playwright on NODE_PATH:
TREE_PASSWORD=... node tools/test_strip.js
```

The simulator **imports the board's real `code.py`** and hands it real HTTP
requests, with `tools/fake_hardware.py` standing in for the CircuitPython
modules it expects. The routes, the auth, the geometry and the patterns are
therefore the same code that runs on the Pico — there is no second
implementation to drift out of step with it, which there used to be. Only
the LEDs are pretend.

A few simulator-only endpoints exist for driving the pretend hardware:
`/api/sim/frame` reads the strip, `/api/sim/grid` reads the board's game
grid, and `/api/sim/press` presses a physical button — through the
firmware's own debouncing, not around it.

## HTTP API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/state` | Mode, config, pattern list, free memory |
| `GET` | `/api/geometry` | Loop lengths and the per-pixel angle/height tables (hex) |
| `GET` | `/api/frame` | The frame currently on the tree, as hex |
| `GET` | `/api/input` | Drain queued button presses (used as a controller by the web app) |
| `POST` | `/api/time` | Tell the board the time, as minutes past midnight (open to anyone) |
| `POST` | `/api/login` | Sign in; sets an HttpOnly session cookie |
| `POST` | `/api/logout` | End the session |
| `POST` | `/api/password` | Change the admin email or password (signed in) |
| `POST` | `/api/frame` | Show a frame: `3 × num_pixels` raw bytes, or the same as hex |
| `POST` | `/api/config` | Apply and save a partial config update — signed in, except for the idle pattern, speed, brightness, palette, cycling and the snake settings, which a guest may change |
| `POST` | `/api/mode` | `{"mode": "idle"}` or `{"mode": "off"}` |
| `POST` | `/api/test` | Calibration dot, front line, ring, quadrants, markers (signed in) |
| `POST` | `/api/restart` | Reload CircuitPython (signed in) |

```sh
# paint every pixel dim red, from anywhere on the network
python3 -c "import sys; sys.stdout.write('200000'*300)" \
  | curl -s --data-binary @- http://192.168.4.1/api/frame
```

A frame holds the tree until another arrives; four seconds of silence and
the idle show takes back over.

## Notes and limits

* **Power.** 300 WS2812s at full white is around 18 A, and 600 about 36 A.
  The default brightness is 45 %, and the games and patterns are mostly
  dark, but drive the strip from a proper 5 V supply rather than the Pico's
  USB rail, and inject power at both ends of a long run.
* **More than one reel.** Chain them end to end — data out of the first into
  data in of the second — and set the total in **Admin → Number of pixels**
  (two 300-LED reels is 600). A second reel on its own data pin is not
  supported; the board drives one strip.
* **Long strips and frame rate.** A WS2812 takes about 30 µs to clock in, so
  600 pixels cost roughly 18 ms per frame before anything is rendered. The
  default 30 fps is near the ceiling at that length. Admin shows the rate
  the strip is really getting and says when it is short of the setting.
* **Frame rate.** Frames are posted at about 15 per second, which is plenty
  for these games over a local hotspot. The idle patterns render on the
  board at the frame rate set in Admin (30 fps by default); `Fireplace` is
  the most expensive, so drop the rate if you add a much longer strip.
  Admin reports the frame rate the strip is *actually* getting, which is the
  quickest way to tell whether the lights are being driven properly.
* **The web page competes with the lights.** The board's HTTP server is
  synchronous: nothing is rendered while a request is being answered. So the
  page mirrors the tree gently (about twice a second, and not at all while
  the page is in the background), button presses ride back on the reply to a
  frame rather than costing a request of their own, and the socket timeout
  is cut to 0.25 s so a phone that stalls mid-request cannot freeze the
  strip for a whole second.
* **Columns vs pixels.** The game grid is 16 columns wide by default, but
  the top loop of a 300-pixel, 12-rotation tree only has 9 pixels. Cells
  with no pixel of their own borrow the nearest one in the same loop, so
  nothing is invisible — neighbouring columns just share a light near the
  top. Admin tells you when that is happening.
* **One player at a time.** Whoever posted the most recent frame owns the
  tree.
* **Memory.** Admin shows the board's free memory. If you extend this a lot
  further and run short, compile the modules with `mpy-cross` (`tree.mpy`,
  `patterns.mpy`) — the `www/` files cost nothing, as they are streamed
  straight from flash.
