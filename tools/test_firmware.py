#!/usr/bin/env python3
"""Exercise the real code.py against mock CircuitPython hardware.

    python3 tools/test_firmware.py

Stubs out board / neopixel / wifi / socketpool / adafruit_httpserver, imports
``code.py`` for real, then drives its actual route handlers and animation
step.  Catches the mistakes a simulator cannot: wrong handler logic, bad
pixel writes, or config changes that fail to resize a buffer.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_hardware
from fake_hardware import FakePin, FakeRequest, install_stubs  # noqa: F401

ROOT = fake_hardware.ROOT

FAILURES = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (("  [" + str(detail) + "]") if detail else ""))
    if not ok:
        FAILURES.append(name)


# ----------------------------------------------------------------- tests ---
def main():
    # Keep the test out of the real /config.json: on a board that path is the
    # CIRCUITPY root, but here it would be the machine's filesystem root and
    # would leak state between runs.
    import tempfile

    handle = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    handle.close()
    os.unlink(handle.name)

    firmware = fake_hardware.load_firmware(handle.name)
    import tree as tree_module
    import pwhash

    # Sign in with a credential of this test's own making, so the real
    # default password never has to live in the repository.
    TEST_EMAIL = "tester@example.com"
    TEST_PASSWORD = "five-random-words-go-here"
    salt = pwhash.random_hex(16)
    digest, rounds = pwhash.hash_password(TEST_PASSWORD, salt)
    firmware.cfg["admin_email"] = TEST_EMAIL
    firmware.cfg["admin_salt"] = salt
    firmware.cfg["admin_hash"] = digest
    firmware.cfg["admin_rounds"] = rounds

    session = {}

    def call(method, path, body=b"", auth=True):
        request = rig_request(body, method, auth and session or None)
        return firmware.server.routes[(method, path)](request)

    def rig_request(body, method, cookies):
        return FakeRequest(body, method, cookies=cookies or {})

    def sign_in(email=TEST_EMAIL, password=TEST_PASSWORD):
        response = firmware.server.routes[("POST", "/api/login")](
            FakeRequest({"email": email, "password": password}, "POST")
        )
        cookie = response.headers.get("Set-Cookie", "")
        if "tree_session=" in cookie and response.status[0] == 200:
            token = cookie.split("tree_session=")[1].split(";")[0]
            if token:
                session["tree_session"] = token
        return response

    # ------------------------------------------------------------- auth ---
    check("starts signed out", call("GET", "/api/state").data["authed"] is False)
    check("wifi password is hidden from a guest",
          call("GET", "/api/state").data["config"]["ap_password"] == "",
          repr(call("GET", "/api/state").data["config"]["ap_password"]))
    check("admin email is not a secret",
          call("GET", "/api/state").data["config"]["admin_email"] == TEST_EMAIL)
    check("password hash is never handed out",
          call("GET", "/api/state").data["config"]["admin_hash"] == "")

    check("a guest cannot reshape the tree",
          call("POST", "/api/config", {"turns": 20}).status[0] == 401,
          call("POST", "/api/config", {"turns": 20}).status)
    check("and the tree is unchanged",
          firmware.geo.turns == tree_module.DEFAULTS["turns"], firmware.geo.turns)
    check("a guest cannot run the test patterns",
          call("POST", "/api/test", {"kind": "front_line"}).status[0] == 401)
    check("a guest cannot restart the board",
          call("POST", "/api/restart", {}).status[0] == 401)
    check("a guest cannot change the password",
          call("POST", "/api/password", {"current": "x"}).status[0] == 401)
    check("but a guest may change the idle pattern",
          call("POST", "/api/config", {"idle_pattern": "snowfall"}).status[0] == 200)
    check("and may play",
          call("POST", "/api/frame", bytes([1, 1, 1] * 300)).status[0] == 200)
    check("a guest mixing play and setup keys is refused whole",
          call("POST", "/api/config", {"idle_speed": 2.0, "turns": 9}).status[0] == 401
          and firmware.cfg["idle_speed"] != 2.0,
          firmware.cfg["idle_speed"])

    check("the wrong password is refused", sign_in(password="nope").status[0] == 401)
    check("the right password with the wrong email is refused",
          sign_in(email="someone@else.com").status[0] == 401)
    check("no session was handed out", call("GET", "/api/state").data["authed"] is False)

    # five failures in a row should hold the door shut
    for _ in range(5):
        sign_in(password="nope")
    locked = sign_in()
    check("too many attempts locks the login", locked.status[0] == 429, locked.status)
    firmware.locked_until = 0.0
    del firmware.login_failures[:]

    response = sign_in()
    check("signing in works", response.status[0] == 200 and session.get("tree_session"),
          response.status)
    check("the cookie is HttpOnly and same-site",
          "HttpOnly" in response.headers["Set-Cookie"]
          and "SameSite=Strict" in response.headers["Set-Cookie"],
          response.headers["Set-Cookie"])
    check("now signed in", call("GET", "/api/state").data["authed"] is True)
    check("and the wifi password comes back",
          call("GET", "/api/state").data["config"]["ap_password"] != "")
    check("the hash was re-stretched for this board",
          firmware.cfg["admin_rounds"] == pwhash.ROUNDS, firmware.cfg["admin_rounds"])
    check("and the old password still works after re-stretching",
          pwhash.verify_password(TEST_PASSWORD, firmware.cfg["admin_salt"],
                                 firmware.cfg["admin_hash"], firmware.cfg["admin_rounds"]))

    check("a made-up cookie is not a session",
          firmware.server.routes[("GET", "/api/state")](
              FakeRequest(b"", "GET", cookies={"tree_session": "0" * 48})
          ).data["authed"] is False)

    check("boot created the strip", firmware.pixels.count == 300, firmware.pixels.count)
    check("hotspot started", firmware.wifi.radio.ap is not None, firmware.wifi.radio.ap)
    check(
        "routes registered",
        set(firmware.server.routes.keys())
        >= {
            ("GET", "/api/state"),
            ("GET", "/api/geometry"),
            ("GET", "/api/frame"),
            ("POST", "/api/frame"),
            ("POST", "/api/config"),
            ("POST", "/api/mode"),
            ("POST", "/api/test"),
        },
        sorted(firmware.server.routes.keys()),
    )

    # --- idle rendering ---
    firmware.step(1000.0)
    lit = sum(1 for c in firmware.pixels.buffer if sum(c) > 0)
    check("idle pattern reaches the strip", lit > 0, "%d pixels lit" % lit)

    # every pattern, rendered through the real push() path
    bad = []
    for name in firmware.patterns.NAMES:
        firmware.show.set_pattern(name, 0.0)
        for k in range(8):
            firmware.last_render_at = 0
            firmware.step(2000.0 + k)
        if any(len(c) != 3 or any(x < 0 or x > 255 for x in c) for c in firmware.pixels.buffer):
            bad.append(name)
    check("every pattern writes valid colours", not bad, bad)

    # --- live frames ---
    body = bytes([9, 20, 30] * 300)
    response = call("POST", "/api/frame", body)
    check("frame accepted", response.status[0] == 200, response.status)
    check("frame reply carries the button queue", "presses" in response.data, response.data)
    check("frame reached the strip", firmware.pixels.buffer[0] == (9, 20, 30), firmware.pixels.buffer[0])
    check("mode switched to live", firmware.mode == "live", firmware.mode)

    readback = call("GET", "/api/frame").data
    check("frame read-back matches", readback["hex"][:6] == "09141e", readback["hex"][:6])

    # hex bodies (for curl / debugging)
    call("POST", "/api/frame", ("ff0000" * 300).encode())
    check("hex frame accepted", firmware.pixels.buffer[0] == (255, 0, 0), firmware.pixels.buffer[0])

    # A short frame is a frame that lost its tail on the way, not an
    # instruction to turn the rest of the tree off.  Blanking what it does
    # not mention would flash the top of the tree dark on every stutter, so
    # the rest of the picture stays put and the reply says how much landed.
    call("POST", "/api/frame", bytes([9, 9, 9] * firmware.geo.n))
    short = call("POST", "/api/frame", bytes([1, 2, 3] * 10))
    check(
        "a short frame keeps the rest of the picture",
        firmware.pixels.buffer[9] == (1, 2, 3) and firmware.pixels.buffer[10] == (9, 9, 9),
        "%s / %s" % (firmware.pixels.buffer[9], firmware.pixels.buffer[10]),
    )
    check("and says how much of it arrived", short.data.get("pixels") == 10,
          short.data.get("pixels"))
    full = call("POST", "/api/frame", bytes([4, 5, 6] * firmware.geo.n))
    check("a whole frame still reports the whole tree",
          full.data.get("pixels") == firmware.geo.n, full.data.get("pixels"))

    check("empty frame rejected", call("POST", "/api/frame", b"").status[0] == 400)
    check("garbage body rejected", call("POST", "/api/frame", b"not hex at all").status[0] == 400)

    # --- a body that arrives in pieces ---
    #
    # The regression this guards: the stock server gives up on the first
    # socket timeout, and ours runs a quarter-second one so a stalled phone
    # cannot freeze the tree.  A 600-light frame is 1800 bytes, which a
    # phone sends in several TCP segments, and a quarter-second gap between
    # two of them is ordinary on wifi -- so the body came back truncated,
    # /api/frame rejected it, and because fetch does not throw on a 400 the
    # page happily animated its own preview while the tree ran its idle
    # show.  A quiet moment has to be waited through.
    class PiecemealSocket:
        """A socket that dawdles: None means "timed out, still coming"."""

        def __init__(self, pieces):
            self.pieces = list(pieces)
            self.reads = 0

        def recv_into(self, buffer, length):
            self.reads += 1
            if not self.pieces:
                raise OSError("timed out")
            piece = self.pieces.pop(0)
            if piece is None:
                raise OSError("timed out")
            buffer[: len(piece)] = piece
            return len(piece)

    body = bytes(range(60)) * 30                      # 1800 bytes, as a 600-light frame
    pieces = [body[i:i + 400] for i in range(0, len(body), 400)]
    dawdling = PiecemealSocket([pieces[0], None, pieces[1], None, None, *pieces[2:]])
    got = firmware.server._receive_body_bytes(dawdling, b"", len(body))
    check("a body split across pauses still arrives whole", got == body,
          "%d of %d bytes in %d reads" % (len(got), len(body), dawdling.reads))

    hung_up = PiecemealSocket([pieces[0], b""])
    got = firmware.server._receive_body_bytes(hung_up, b"", len(body))
    check("but a phone that hangs up does not hold the tree up",
          len(got) == len(pieces[0]) and hung_up.reads == 2,
          "%d bytes in %d reads" % (len(got), hung_up.reads))

    # live mode times out back to the idle show
    firmware.step(firmware.last_frame_at + firmware.LIVE_TIMEOUT + 1)
    check("live mode times out to idle", firmware.mode == "idle", firmware.mode)

    # --- config ---
    state = call("POST", "/api/config", {"turns": 16, "top_ratio": 0.3}).data
    check("turns applied", state["config"]["turns"] == 16, state["config"]["turns"])
    check("loops add up", sum(firmware.geo.counts) == firmware.geo.n, firmware.geo.counts)
    check("no restart demanded for shape changes", state["restart_needed"] is False)

    state = call("POST", "/api/config", {"num_pixels": 150}).data
    check("pixel count resizes the strip", firmware.pixels.count == 150, firmware.pixels.count)
    check("frame buffer resized", len(firmware.frame) == 150, len(firmware.frame))
    firmware.last_render_at = 0
    firmware.step(3000.0)
    check("renders at the new length", firmware.pixels.shows > 0)

    # Two 300-LED reels chained together.
    call("POST", "/api/config", {"num_pixels": 300, "turns": 12, "loop_counts": [], "start_offset": 0})
    call("POST", "/api/config", {"num_pixels": 600})
    check("a second reel doubles the strip", firmware.pixels.count == 600 and firmware.geo.n == 600,
          "%d pixels" % firmware.pixels.count)
    check("all 600 are spread over the levels",
          sum(firmware.geo.counts) == 600 and firmware.geo.used == 600,
          "%d in levels, used to %d" % (sum(firmware.geo.counts), firmware.geo.used))
    firmware.last_render_at = 0
    firmware.mode = "idle"
    firmware.show.set_pattern("solid", 0.0)
    firmware.step(4100.0)
    check("the far end of the second reel lights up",
          sum(firmware.pixels.buffer[599]) > 0, firmware.pixels.buffer[599])
    body = bytes([3, 4, 5] * 600)
    call("POST", "/api/frame", body)
    check("a 600-pixel frame is accepted whole",
          firmware.pixels.buffer[599] == (3, 4, 5), firmware.pixels.buffer[599])
    call("POST", "/api/config", {"num_pixels": 300})

    state = call("POST", "/api/config", {"ap_ssid": "Tree2"}).data
    check("wifi change asks for a restart", state["restart_needed"] is True)

    state = call("POST", "/api/config", {"num_pixels": 99999, "turns": -4}).data
    check(
        "out-of-range settings clamped",
        state["config"]["num_pixels"] == 1200 and state["config"]["turns"] == 1,
        "%s px, %s turns" % (state["config"]["num_pixels"], state["config"]["turns"]),
    )
    call("POST", "/api/config", {"num_pixels": 300, "turns": 12, "top_ratio": 0.18})

    check("malformed json ignored", call("POST", "/api/config", b"{{{").data["config"]["turns"] == 12)
    check("unknown pin falls back", call("POST", "/api/config", {"pin": "GP99"}).data["config"]["pin"] == "GP0")
    call("POST", "/api/config", {"pin": "GP0"})

    # --- calibration ---
    result = call("POST", "/api/test", {"kind": "calibrate", "loop": 3, "index": 5, "save": True}).data
    check("front saved for a loop", result["calibrated"][3] is True, result["front"][3])
    check(
        "saved front becomes that loop's front pixel",
        firmware.geo.front_pixel(3) == firmware.geo.starts[3] + 5,
        firmware.geo.front_pixel(3),
    )

    call("POST", "/api/test", {"kind": "front_line"})
    white = [i for i, c in enumerate(firmware.pixels.buffer) if c == (255, 255, 255)]
    check(
        "front line lights one pixel per loop",
        len(white) == firmware.geo.turns
        and white == sorted(firmware.geo.front_pixel(k) for k in range(firmware.geo.turns)),
        "%d lit" % len(white),
    )

    call("POST", "/api/test", {"kind": "quadrants"})
    colors = {c for c in firmware.pixels.buffer}
    check("quadrant test paints four colours", len(colors) == 4, colors)

    call("POST", "/api/test", {"kind": "loop", "loop": 2})
    on = sum(1 for c in firmware.pixels.buffer if sum(c) > 0)
    check("single loop test lights that loop", on == firmware.geo.counts[2], "%d of %d" % (on, firmware.geo.counts[2]))

    # test mode also times out
    firmware.step(firmware.last_test_at + firmware.TEST_TIMEOUT + 1)
    check("test mode times out to idle", firmware.mode == "idle", firmware.mode)

    # --- mode + interpolation ---
    call("POST", "/api/mode", {"mode": "off"})
    check("all-off blanks the strip", all(c == (0, 0, 0) for c in firmware.pixels.buffer))
    check("idle mode restored", call("POST", "/api/mode", {"mode": "idle"}).data["mode"] == "idle")

    call("POST", "/api/test", {"kind": "calibrate", "loop": 0, "index": 0, "save": True})
    call("POST", "/api/test", {"kind": "calibrate", "loop": 11, "index": 4, "save": True})
    before = list(firmware.cfg["front"])
    state = call("POST", "/api/config", {"interpolate_front": True}).data
    after = state["config"]["front"]
    check("interpolation fills the gaps", after != before and all(x is not None for x in after),
          [round(x, 3) for x in after])

    # --- auto-cycle ---
    call("POST", "/api/config", {"idle_cycle": True, "idle_cycle_secs": 5})
    firmware.mode = "idle"
    firmware.cycle_started_at = 10000.0
    firmware.last_render_at = 0
    first = firmware.show.name
    firmware.step(10010.0)
    check("auto-cycle moves to the next pattern", firmware.show.name != first,
          first + " -> " + firmware.show.name)

    # -------------------------------------------------- raw level setup ---
    state = call("POST", "/api/config", {"turns": 3, "loop_counts": [20, 17, 15]}).data
    check("raw level lengths applied", firmware.geo.level_counts == [20, 17, 15],
          firmware.geo.level_counts)
    check("levels can use less than the whole strip",
          firmware.geo.used == 52 and firmware.geo.n == 300,
          "used %d of %d" % (firmware.geo.used, firmware.geo.n))
    check("not treated as automatic", firmware.geo.auto_counts is False)

    firmware.last_render_at = 0
    firmware.mode = "idle"
    firmware.show.set_pattern("solid", 0.0)
    firmware.step(9000.0)
    tail = [c for c in firmware.pixels.buffer[52:] if sum(c) > 0]
    on_tree = [c for c in firmware.pixels.buffer[:52] if sum(c) > 0]
    check("spare pixels past the last level stay dark", not tail,
          "%d of %d lit" % (len(tail), 300 - 52))
    check("the levels themselves light up", len(on_tree) == 52, len(on_tree))

    # level 0 must be the bottom whichever end of the strip starts there
    call("POST", "/api/config", {"start_at_bottom": False})
    heights = firmware.geo.height_of
    lowest = min(range(firmware.geo.turns), key=lambda k: heights[k])
    check("level 0 stays at the bottom when the strip starts at the top",
          firmware.geo.counts[lowest] == 20 and firmware.geo.level_counts == [20, 17, 15],
          "strip order %s, bottom loop has %d" % (firmware.geo.counts, firmware.geo.counts[lowest]))
    call("POST", "/api/config", {"start_at_bottom": True})

    # a set that does not fit is refused and the cone shape comes back
    state = call("POST", "/api/config", {"turns": 3, "loop_counts": [200, 200, 200]}).data
    check("levels that overrun the strip are refused",
          firmware.geo.auto_counts is True and state["config"]["loop_counts"] == [],
          firmware.geo.counts)

    # a lead-in and a tail at the same time
    call("POST", "/api/config", {"turns": 3, "start_offset": 10, "loop_counts": [20, 17, 15]})
    check("lead-in and spare tail together",
          firmware.geo.offset == 10 and firmware.geo.used == 62,
          "offset %d, used %d" % (firmware.geo.offset, firmware.geo.used))
    firmware.last_render_at = 0
    firmware.step(9100.0)
    check("neither lead-in nor tail is ever lit",
          not any(sum(c) for c in firmware.pixels.buffer[:10])
          and not any(sum(c) for c in firmware.pixels.buffer[62:]),
          "lead-in %s tail %s" % (firmware.pixels.buffer[:2], firmware.pixels.buffer[62:64]))

    grid = firmware.geo.build_grid(8)
    cells = {i for row in grid for cell in row for i in cell}
    check("the game grid uses only pixels on the tree",
          min(cells) == 10 and max(cells) == 61 and len(cells) == 52,
          "%d..%d (%d)" % (min(cells), max(cells), len(cells)))

    call("POST", "/api/config", {"turns": 12, "start_offset": 0, "loop_counts": []})

    # --------------------------------------------------- quiet hours ---
    # The window runs past midnight, which is the case worth being sure of.
    for start, end, label, expected in (
        (22 * 60, 6 * 60, "22:00-06:00",
         {8 * 60: False, 21 * 60: False, 22 * 60: True, 2 * 60: True,
          5 * 60 + 59: True, 6 * 60: False}),
        (9 * 60, 17 * 60, "09:00-17:00",
         {8 * 60: False, 12 * 60: True, 17 * 60: False, 2 * 60: False}),
        (0, 0, "off", {0: False, 12 * 60: False, 23 * 60: False}),
    ):
        wrong = [m for m, want in expected.items()
                 if tree_module.in_quiet_hours(m, start, end) != want]
        check("quiet window %s" % label, not wrong,
              "wrong at %s" % [("%02d:%02d" % (m // 60, m % 60)) for m in wrong])

    check("the board starts not knowing the time",
          call("GET", "/api/state").data["clock"]["known"] is False)
    check("and so does not sleep", firmware.quiet_now() is False)

    # Anyone may set it: the board cannot know on its own, and the first
    # phone to open the page after a power cut should just put it right.
    reply = firmware.server.routes[("POST", "/api/time")](
        FakeRequest({"minutes": 23 * 60 + 30}, "POST")
    )
    check("a guest may tell it the time", reply.status[0] == 200, reply.status)
    check("and it believes them", firmware.now_minutes() == 23 * 60 + 30,
          firmware.now_minutes())
    check("nonsense is refused",
          firmware.server.routes[("POST", "/api/time")](
              FakeRequest({"minutes": "half past"}, "POST")).status[0] == 400)

    check("it knows it is quiet now", firmware.quiet_now() is True)

    # The idle show stops; the strip goes dark and stays dark.
    firmware.mode = "idle"
    firmware.quiet_blanked = False
    firmware.show.set_pattern("solid", 0.0)
    firmware.last_render_at = 0
    firmware.step(8000.0)
    check("the tree turns itself off during quiet hours",
          not any(sum(colour) for colour in firmware.pixels.buffer),
          "%d lit" % sum(1 for c in firmware.pixels.buffer if sum(c) > 0))
    shows = firmware.pixels.shows
    firmware.last_render_at = 0
    firmware.step(8001.0)
    check("and does not keep rewriting the strip", firmware.pixels.shows == shows,
          "%d extra writes" % (firmware.pixels.shows - shows))

    # The page reads the frame buffer, so it has to agree with the strip --
    # otherwise the preview animates a tree that is actually dark.
    readback = call("GET", "/api/frame").data["hex"]
    check("the page is told the tree is dark, not left showing the old frame",
          set(readback) == {"0"}, readback[:32])

    # ...but somebody who turns up and plays still gets lights.
    call("POST", "/api/frame", bytes([80, 80, 80]) * firmware.geo.n)
    check("a phone can still light it during quiet hours",
          sum(1 for c in firmware.pixels.buffer if sum(c) > 0) > 0)
    firmware.step(firmware.last_frame_at + firmware.LIVE_TIMEOUT + 1)
    firmware.last_render_at = 0
    firmware.step(8100.0)
    check("and it goes dark again when they stop",
          not any(sum(colour) for colour in firmware.pixels.buffer))

    # Morning.
    firmware.set_clock(9 * 60)
    check("awake again in the morning", firmware.quiet_now() is False)
    firmware.mode = "idle"
    firmware.last_render_at = 0
    firmware.step(8200.0)
    check("and the idle show comes back",
          sum(1 for c in firmware.pixels.buffer if sum(c) > 0) > 0)

    # When should be an admin decision, even though what time it is is not.
    check("a guest cannot change when it sleeps",
          call("POST", "/api/config", {"quiet_from": 60}, auth=False).status[0] == 401)
    state = call("POST", "/api/config", {"quiet_enabled": True, "quiet_from": 20 * 60,
                                         "quiet_to": 7 * 60}).data
    check("an admin can", state["config"]["quiet_from"] == 20 * 60,
          state["config"]["quiet_from"])
    check("and it is reported back", call("GET", "/api/state").data["clock"]["from"] == 20 * 60)

    # Switched off, the time no longer matters.
    call("POST", "/api/config", {"quiet_enabled": False})
    firmware.set_clock(2 * 60)
    check("with quiet hours off it stays awake at 02:00", firmware.quiet_now() is False)
    call("POST", "/api/config", {"quiet_enabled": True, "quiet_from": 22 * 60,
                                 "quiet_to": 6 * 60})
    firmware.set_clock(12 * 60)
    firmware.quiet_blanked = False

    # ------------------------------------------- the grid and the strip ---
    # push() blanks everything outside [offset, used), so a grid cell must
    # never hold a pixel from outside it -- anything there is lit by the
    # page and then thrown away by the board.  The browser builds the same
    # grid, and got this wrong: it walked the whole strip, and pixels on no
    # loop defaulted to loop 0 and piled into the bottom row.
    for label, patch in (
        ("whole strip", {"num_pixels": 300, "turns": 12, "loop_counts": [], "start_offset": 0}),
        ("spare tail", {"num_pixels": 600, "turns": 3, "loop_counts": [20, 17, 15]}),
        ("lead-in", {"num_pixels": 300, "turns": 12, "loop_counts": [], "start_offset": 120}),
        ("both ends", {"num_pixels": 600, "turns": 4, "loop_counts": [30, 25, 20, 15],
                       "start_offset": 40}),
    ):
        call("POST", "/api/config", patch)
        geometry = firmware.geo
        grid = geometry.build_grid(firmware.cfg["cols"])
        covered = set()
        empty = 0
        for row in grid:
            for cell in row:
                if not cell:
                    empty += 1
                covered.update(cell)
        outside = [i for i in covered if i < geometry.offset or i >= geometry.used]
        check(
            "grid holds only pixels on the tree (%s)" % label,
            not outside and not empty,
            "%d outside [%d,%d), %d empty" % (len(outside), geometry.offset, geometry.used, empty),
        )
        check(
            "grid covers the whole tree (%s)" % label,
            len(covered) == geometry.used - geometry.offset,
            "%d of %d" % (len(covered), geometry.used - geometry.offset),
        )

        # And a full frame really does light exactly the tree, no more.
        call("POST", "/api/frame", bytes([60, 60, 60]) * geometry.n)
        on = sum(1 for colour in firmware.pixels.buffer if sum(colour) > 0)
        check(
            "a full frame lights exactly the tree (%s)" % label,
            on == geometry.used - geometry.offset,
            "%d lit, %d on the tree" % (on, geometry.used - geometry.offset),
        )

    # The page needs to be able to tell you about this, so the numbers have
    # to be in what it is given.
    described = call("GET", "/api/geometry").data
    check("geometry tells the page how much of the strip is in use",
          all(key in described for key in ("n", "offset", "used")),
          sorted(described.keys()))

    call("POST", "/api/config", {"num_pixels": 300, "turns": 12, "loop_counts": [],
                                 "start_offset": 0})

    # --------------------------------------------------- captive portal ---
    import captive

    packed = captive.pack_address("192.168.4.1")
    check("an address packs to four bytes", packed == b"\xc0\xa8\x04\x01", packed)
    for bad_address in ("", "1.2.3", "1.2.3.4.5", "300.1.1.1", "a.b.c.d"):
        try:
            captive.pack_address(bad_address)
            check("rejects the address %r" % bad_address, False)
        except ValueError:
            check("rejects the address %r" % bad_address, True)

    def query(name, qtype=1, qclass=1, ident=b"\x12\x34", flags=b"\x01\x00"):
        body = b""
        for label in name.split("."):
            body += bytes([len(label)]) + label.encode()
        body += b"\x00" + bytes([qtype >> 8, qtype & 0xFF, qclass >> 8, qclass & 0xFF])
        return ident + flags + b"\x00\x01\x00\x00\x00\x00\x00\x00" + body

    reply = captive.build_reply(query("captive.apple.com"), packed)
    check("a lookup is answered", reply is not None)
    check("with the same id", reply[0:2] == b"\x12\x34", reply[0:2])
    check("marked as an authoritative response", reply[2] & 0x84 == 0x84, hex(reply[2]))
    check("with exactly one answer", reply[6] == 0 and reply[7] == 1, reply[6:8])
    check("and that answer is the board", reply[-4:] == packed, reply[-4:])
    check("the question is echoed back", query("captive.apple.com")[12:] in reply)

    check("AAAA is answered with no address, so the client falls back to IPv4",
          captive.build_reply(query("x.test", qtype=28), packed)[6:8] == b"\x00\x00")
    check("ANY is answered", captive.build_reply(query("x.test", qtype=255), packed)[6:8] == b"\x00\x01")
    check("MX is not given a bogus A record",
          captive.build_reply(query("x.test", qtype=15), packed)[6:8] == b"\x00\x00")

    malformed = (
        b"", b"\x00" * 11,
        bytes([0, 1, 0x84, 0, 0, 1, 0, 0, 0, 0, 0, 0]) + b"\x02hi\x00\x00\x01\x00\x01",
        bytes([0, 1, 0x01, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
        bytes([0, 1, 0x01, 0, 0, 2, 0, 0, 0, 0, 0, 0]) + b"\x02hi\x00\x00\x01\x00\x01",
        bytes([0, 1, 0x01, 0, 0, 1, 0, 0, 0, 0, 0, 0]) + b"\x3faaa",
        bytes([0, 1, 0x01, 0, 0, 1, 0, 0, 0, 0, 0, 0]) + b"\x02hi\x00",
        bytes([0, 1, 0x01, 0, 0, 1, 0, 0, 0, 0, 0, 0]) + b"\x01a" * 400,
    )
    refused = all(captive.build_reply(packet, packed) is None for packet in malformed)
    check("malformed queries are refused, not answered", refused)

    # Anyone within range of the hotspot can send us UDP, so this has to
    # survive whatever arrives.
    import random as _random

    _random.seed(1234)
    base = query("fuzz.test")
    crashes = 0
    for i in range(4000):
        if i % 2:
            packet = bytes(_random.randrange(256) for _ in range(_random.randrange(0, 80)))
        else:
            packet = bytearray(base)
            for _ in range(_random.randrange(1, 6)):
                packet[_random.randrange(len(packet))] = _random.randrange(256)
            packet = bytes(packet)
        try:
            captive.build_reply(packet, packed)
        except Exception:
            crashes += 1
    check("4000 fuzzed packets, no crash", crashes == 0, "%d crashes" % crashes)

    # --- the probe answers, through the real routes ---
    def probe(path, host="captive.apple.com", client="192.168.4.9"):
        # path matters: the handler decides on it, so it has to be set here
        # the way the real server sets it from the request line.
        request = FakeRequest(b"", "GET", headers={"Host": host}, path=path,
                              client_address=(client, 51000))
        handler = firmware.server._find_handler("GET", path)
        return handler(request) if handler else None

    firmware.portal = object()  # pretend the hotspot is up
    firmware.portal_url = "http://192.168.4.1/"
    firmware.satisfied.clear()

    for path in captive.PROBES:
        response = probe(path)
        check("unseen phone is sent to the tree: %s" % path,
              response.status[0] == 302
              and response.headers.get("Location") == "http://192.168.4.1/",
              response.status)

    check("and so is anything else they type",
          probe("/some/page", host="example.com").status[0] == 302)

    firmware.satisfied["192.168.4.9"] = firmware.time.monotonic() + 600
    for path, (code, body, _type) in captive.PROBES.items():
        response = probe(path)
        check("a phone that has seen the tree is left alone: %s" % path,
              response.status[0] == code and response.body == body,
              "%s %r" % (response.status, response.body[:30]))

    check("but browsing still lands on the tree",
          probe("/anything", host="bbc.co.uk").status[0] == 302)
    check("a phone from another address is still sent to the tree",
          probe("/generate_204", client="192.168.4.77").status[0] == 302)

    firmware.satisfied.clear()
    firmware.portal = None
    check("with the portal off, unknown paths are plain 404s",
          probe("/generate_204").status[0] == 404)

    state = call("GET", "/api/state").data
    check("state reports the portal", "portal" in state and state["portal"]["running"] is False,
          state.get("portal"))
    check("the portal is a restart-level setting", "captive_portal" in tree_module.RESTART_KEYS)

    # ---------------------------------------------------------- buttons ---
    check("buttons off by default", not firmware.controls.active)
    check("no input queued when there are no buttons", call("GET", "/api/input").data["presses"] == [])

    state = call("POST", "/api/config", {"buttons_enabled": True}).data
    check("buttons claim their pins", firmware.controls.active, sorted(firmware.controls.pins))
    check(
        "all five buttons wired",
        sorted(firmware.controls.pins) == ["down", "left", "right", "select", "up"],
        sorted(firmware.controls.pins),
    )
    check("no warnings for a clean wiring", firmware.controls.warnings == [], firmware.controls.warnings)
    check("state reports the buttons", state["buttons"]["active"] is True, state["buttons"])

    # a pin that clashes with the strip is refused, not fatal
    state = call("POST", "/api/config", {"button_up": "GP0"}).data
    check(
        "strip pin refused for a button",
        "up" not in firmware.controls.pins and len(firmware.controls.warnings) == 1,
        firmware.controls.warnings,
    )
    state = call("POST", "/api/config", {"button_up": "GP44"}).data
    check(
        "unknown pin refused with a warning",
        "up" not in firmware.controls.pins and firmware.controls.warnings,
        firmware.controls.warnings,
    )
    call("POST", "/api/config", {"button_up": "GP2"})
    check("good pin restored", "up" in firmware.controls.pins, sorted(firmware.controls.pins))

    def tap(label, at, hold=0.1):
        """Press and release a button across enough polls to debounce."""
        io = firmware.controls.pins[label]
        io.press()
        firmware.handle_buttons(at)
        firmware.handle_buttons(at + 0.05)
        io.release()
        firmware.handle_buttons(at + hold)
        firmware.handle_buttons(at + hold + 0.05)

    # --- idle: left/right change pattern, up/down change brightness ---
    firmware.mode = "idle"
    firmware.show.set_pattern("rainbow_spiral", 0.0)
    before = firmware.show.name
    tap("right", 5000.0)
    check("right steps to the next pattern", firmware.show.name != before,
          before + " -> " + firmware.show.name)
    forward = firmware.show.name
    tap("left", 5010.0)
    check("left steps back", firmware.show.name == before, firmware.show.name)

    firmware.cfg["idle_brightness"] = 0.5
    tap("up", 5020.0)
    check("up raises brightness", firmware.cfg["idle_brightness"] > 0.5, firmware.cfg["idle_brightness"])
    tap("down", 5030.0)
    tap("down", 5040.0)
    check("down lowers brightness", firmware.cfg["idle_brightness"] < 0.55, firmware.cfg["idle_brightness"])

    brightness_floor = firmware.cfg["idle_brightness"]
    for k in range(40):
        tap("down", 5100.0 + k)
    check("brightness cannot go to zero", firmware.cfg["idle_brightness"] >= 0.02,
          firmware.cfg["idle_brightness"])

    # --- select starts the on-board game ---
    tap("select", 6000.0)
    check("select starts the on-board game", firmware.onboard_game is not None and firmware.mode == "game",
          firmware.mode)

    firmware.last_render_at = 0
    firmware.step(6001.0)
    lit = sum(1 for c in firmware.pixels.buffer if sum(c) > 0)
    check("on-board game draws on the strip", lit > 0, "%d lit" % lit)

    game = firmware.onboard_game
    check("game grid matches the tree", len(game.grid) == firmware.geo.turns
          and len(game.grid[0]) == firmware.cfg["cols"],
          "%dx%d" % (len(game.grid), len(game.grid[0])))
    check("every game cell has a pixel", all(cell for row in game.grid for cell in row))

    # directions reach the game
    game.body = [(2, 2)]
    game.direction = "right"
    tap("up", 6010.0)
    check("buttons steer the on-board game", game.pending == "up" or game.direction == "up",
          "%s/%s" % (game.pending, game.direction))

    # the spiral wrap climbs a layer, like the strip does
    game.spiral = True
    check("going past the front climbs a layer",
          game._step((3, game.cols - 1), "right") == (4, 0),
          game._step((3, game.cols - 1), "right"))
    game.spiral = False
    check("ring mode stays on its layer",
          game._step((3, game.cols - 1), "right") == (3, 0),
          game._step((3, game.cols - 1), "right"))

    # On the default difficulty the top of the tree joins the bottom, so
    # running off the top wraps round instead of ending the game.  The walls
    # only come back on "hard" -- see the difficulty checks below.
    game.spiral = True
    game.body = [(game.rows - 1, 0)]
    game.direction = "up"
    game.dead_at = 0.0
    game._advance(6100.0)
    check("running off the top wraps round by default",
          game.dead_at == 0 and game.body[0][0] == 0,
          "head now at %s" % (game.body[0],))

    # --- difficulty ---
    for level, wraps, self_kills in (("gentle", True, False),
                                     ("normal", True, True),
                                     ("hard", False, True)):
        call("POST", "/api/config", {"snake_difficulty": level})
        fresh = firmware.snake_game.Snake(
            firmware.geo, firmware.cfg["cols"], True, firmware.cfg["snake_difficulty"]
        )
        rows = fresh.rows
        fresh.body = [(rows - 1, 2)]
        fresh.direction = "up"
        fresh.dead_at = 0.0
        fresh._advance(100.0)
        survived_top = fresh.dead_at == 0.0

        doubled = firmware.snake_game.Snake(
            firmware.geo, firmware.cfg["cols"], True, firmware.cfg["snake_difficulty"]
        )
        doubled.body = [(2, 2), (1, 2), (1, 3), (2, 3)]
        doubled.direction = "down"
        doubled.dead_at = 0.0
        doubled._advance(100.0)
        bit_itself = doubled.dead_at > 0.0

        check(
            "on-board snake: %s" % level,
            survived_top == wraps and bit_itself == self_kills,
            "wraps=%s self-kills=%s" % (survived_top, bit_itself),
        )

    # An unknown level falls back to whatever the default is, rather than to a
    # name written out here that can drift from tree.py.
    check("difficulty is rejected if unknown",
          call("POST", "/api/config", {"snake_difficulty": "sideways"})
          .data["config"]["snake_difficulty"] == tree_module.DEFAULTS["snake_difficulty"])
    call("POST", "/api/config", {"snake_difficulty": "normal"})

    # Snake's rules live twice: in tree.py for the board's own game, and in
    # src/games.js for the one your phone plays.  They have to agree, or the
    # same difficulty feels different depending on who is driving -- so read
    # the browser's copy and compare it with ours.
    games_js = open(os.path.join(ROOT, "src", "games.js")).read()
    rules_js = games_js.split("const SNAKE_RULES", 1)[1].split("};", 1)[0]
    web_rules = {}
    for line in rules_js.splitlines():
        line = line.strip()
        if ":" not in line or "{" not in line:
            continue
        level, body = line.split(":", 1)
        fields = {}
        for part in body.strip().strip("{},").split(","):
            if ":" in part:
                key, value = part.split(":", 1)
                fields[key.strip()] = value.strip()
        if fields:
            web_rules[level.strip()] = fields

    check("the browser knows the same difficulties",
          set(web_rules) == set(tree_module.SNAKE_DIFFICULTIES), sorted(web_rules))

    for level, ours in sorted(tree_module.SNAKE_DIFFICULTIES.items()):
        theirs = web_rules.get(level, {})
        # tree.py counts seconds, games.js counts milliseconds.
        same = (
            theirs.get("wrap") == ("true" if ours["wrap"] else "false")
            and theirs.get("selfCollide") == ("true" if ours["self_collide"] else "false")
            and abs(int(theirs.get("start", -1)) / 1000.0 - ours["start"]) < 1e-9
            and abs(int(theirs.get("fastest", -1)) / 1000.0 - ours["fastest"]) < 1e-9
            and abs(int(theirs.get("step", -1)) / 1000.0 - ours["step"]) < 1e-9
        )
        check("board and browser agree on %s" % level, same,
              "board=%s browser=%s" % (ours, theirs))

    # The picker on the Play tab and the catalogue it dispatches to are two
    # more lists that have to match.
    html = open(os.path.join(ROOT, "src", "index.html")).read()
    picker = html.split('id="gamePicker"', 1)[1].split("</div>", 1)[0]
    offered = re.findall(r'data-game="([^"]+)"', picker)
    catalogue = games_js.split("catalogue: {", 1)[1]
    missing = [g for g in offered
               if not re.search(r"\b%s:\s*\{" % re.escape(g), catalogue)]
    check("every game on the picker exists", offered and not missing,
          "picker=%s missing=%s" % (offered, missing))

    # "Slow fun and easy": a six-loop tree gives you six rows, so a fast
    # snake is unplayable rather than hard.
    check("snake starts slow enough for a short tree",
          all(v["start"] >= 0.3 for v in tree_module.SNAKE_DIFFICULTIES.values()),
          {l: v["start"] for l, v in tree_module.SNAKE_DIFFICULTIES.items()})

    # the board's game picks the setting up when it starts
    firmware.mode = "idle"
    call("POST", "/api/config", {"snake_difficulty": "hard"})
    tap("select", 6500.0)
    check("on-board game uses the configured difficulty",
          firmware.onboard_game is not None
          and firmware.onboard_game.rules is firmware.tree.SNAKE_DIFFICULTIES["hard"],
          firmware.cfg["snake_difficulty"])
    call("POST", "/api/config", {"snake_difficulty": "normal"})
    firmware.mode = "idle"

    # --- holding select leaves the game ---
    io = firmware.controls.pins["select"]
    io.press()
    firmware.handle_buttons(6200.0)
    firmware.handle_buttons(6200.05)
    firmware.handle_buttons(6201.0)   # past the hold threshold
    io.release()
    firmware.handle_buttons(6201.2)
    check("holding select leaves the on-board game",
          firmware.onboard_game is None and firmware.mode == "idle", firmware.mode)

    # --- presses are queued for the web app while a phone is driving ---
    del firmware.input_queue[:]
    call("POST", "/api/frame", bytes([5, 5, 5] * firmware.geo.n))
    check("phone takes over", firmware.mode == "live", firmware.mode)
    tap("left", 7000.0)
    tap("select", 7010.0)
    queued = call("GET", "/api/input").data["presses"]
    check("presses queued for the web app", queued == ["left", "select"], queued)
    check("queue drains on read", call("GET", "/api/input").data["presses"] == [])

    # ... and the same queue rides back on a frame POST, so a phone that is
    # driving needs no extra request to read its controller.
    tap("right", 7020.0)
    reply = call("POST", "/api/frame", bytes([2, 2, 2] * firmware.geo.n)).data
    check("frame reply returns the presses", reply["presses"] == ["right"], reply)
    check("frame reply drains the queue",
          call("POST", "/api/frame", bytes([2, 2, 2] * firmware.geo.n)).data["presses"] == [])

    firmware.mode = "live"
    firmware.show.set_pattern("rainbow_spiral", 0.0)
    held = firmware.show.name
    tap("right", 7100.0)
    check("buttons do not change the board while a phone is driving",
          firmware.show.name == held, firmware.show.name)

    # stale presses are dropped rather than replayed
    del firmware.input_queue[:]
    firmware.input_queue.append((0.0, "up"))
    check("stale presses are dropped", call("GET", "/api/input").data["presses"] == [])

    # a phone frame stops the on-board game
    firmware.mode = "idle"
    tap("select", 7200.0)
    check("game started again", firmware.onboard_game is not None)
    call("POST", "/api/frame", bytes([1, 1, 1] * firmware.geo.n))
    check("a phone frame stops the on-board game",
          firmware.onboard_game is None and firmware.mode == "live", firmware.mode)

    # turning the buttons off releases the pins
    call("POST", "/api/config", {"buttons_enabled": False})
    check("disabling the buttons frees the pins", not firmware.controls.active
          and all(io.deinited for io in FakePin.instances.values() if io.pin.startswith("GP")
                  and io.pin != "GP0"),
          sorted(firmware.controls.pins))

    if os.path.exists(tree_module.CONFIG_PATH):
        saved = json.load(open(tree_module.CONFIG_PATH))
        check("config written to flash", saved.get("turns") == firmware.cfg["turns"], saved.get("turns"))
        os.unlink(tree_module.CONFIG_PATH)
    else:
        check("config written to flash", False, "nothing saved")

    print()
    if FAILURES:
        print("%d FAILURES: %s" % (len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("all firmware checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
