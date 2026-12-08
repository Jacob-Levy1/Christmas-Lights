"""Christmas tree light controller.

A single strip is wrapped around the tree in a spiral.  The board serves a
web app over wifi:

  * nobody connected  -> the tree runs one of the idle patterns by itself
  * a phone connected -> the phone pushes full frames (games, drawing,
                         photos) and the tree shows them immediately
  * the admin tab     -> tree shape, per-loop "front" calibration, idle
                         pattern, brightness and wifi settings

The heavy pixel maths for games and images happens in the browser; the board
exposes its geometry (see :mod:`tree`) and accepts raw RGB frames, which
keeps the Pico's job small and the games smooth.
"""

import binascii
import gc
import json
import time

import board
import ipaddress
import neopixel
import socketpool
import wifi
from adafruit_httpserver import (
    POST,
    FileResponse,
    JSONResponse,
    Request,
    Response,
    Server,
)

import buttons as button_driver
import captive
import patterns
import pwhash
import snake as snake_game
import tree

def body_json(request):
    """Parse a JSON request body, tolerating empty or malformed bodies."""
    try:
        body = request.body
        if not body:
            return {}
        if not isinstance(body, str):
            body = body.decode("utf-8")
        value = json.loads(body)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


MODE_IDLE = "idle"
MODE_LIVE = "live"
MODE_TEST = "test"
MODE_GAME = "game"  # the on-board game, played with the physical buttons

#: Back to the idle show this long after the last frame from a phone.
LIVE_TIMEOUT = 4.0
#: Back to the idle show this long after the last admin test command.
TEST_TIMEOUT = 60.0

cfg = tree.load_config()
config_persisted = True

geo = tree.Geometry(cfg)
frame = [(0, 0, 0)] * geo.n
show = patterns.Patterns(geo, cfg)

mode = MODE_IDLE
last_frame_at = 0.0
last_test_at = 0.0
last_render_at = 0.0
cycle_started_at = 0.0
#: Measured frames actually pushed to the strip, so the admin page can show
#: whether the lights are really being driven.
frames_shown = 0
frames_window_at = 0.0
frames_per_second = 0.0
onboard_game = None
controls = None
input_queue = []
config_dirty = False
last_config_save = 0.0

#: How long a button press waits to be collected by the web app.
INPUT_TTL = 2.0
#: Button-driven changes are applied at once but written to flash lazily, so
#: holding a direction does not hammer the filesystem.
CONFIG_SAVE_DELAY = 20.0

pixels = None
_readback = None
_hardware_signature = None
_active_brightness = None


# --------------------------------------------------------------------------
# LED hardware
# --------------------------------------------------------------------------
def build_pixels():
    """(Re)create the NeoPixel object to match the current config."""
    global pixels, _hardware_signature, _active_brightness

    signature = (cfg["pin"], cfg["num_pixels"], cfg["order"])
    if pixels is not None and signature == _hardware_signature:
        return

    if pixels is not None:
        try:
            pixels.deinit()
        except Exception:  # pragma: no cover
            pass
        pixels = None
        gc.collect()

    pin = getattr(board, cfg["pin"], None)
    if pin is None:
        print("config: unknown pin %r, falling back to GP0" % cfg["pin"])
        cfg["pin"] = "GP0"
        pin = board.GP0

    order = getattr(neopixel, cfg["order"], neopixel.GRB)
    pixels = neopixel.NeoPixel(
        pin,
        cfg["num_pixels"],
        brightness=cfg["idle_brightness"],
        auto_write=False,
        pixel_order=order,
    )
    _hardware_signature = signature
    _active_brightness = cfg["idle_brightness"]


def set_brightness(value):
    global _active_brightness
    if value != _active_brightness:
        pixels.brightness = value
        _active_brightness = value


_slice_assign = True


def push(colors):
    """Write a whole frame to the strip and latch it."""
    global _slice_assign, frames_shown, quiet_blanked
    frames_shown += 1
    # Something has lit the strip, so the quiet-hours blank no longer holds.
    # Without this, a phone that plays at midnight and then walks away
    # leaves its last frame burning until morning.
    quiet_blanked = False
    # Pixels before the first loop are the lead-in from the controller, and
    # anything past the last loop is spare strip.  Neither is on the tree, so
    # keep them dark whatever drew the frame.
    for i in range(geo.offset):
        colors[i] = (0, 0, 0)
    for i in range(geo.used, geo.n):
        colors[i] = (0, 0, 0)
    if _slice_assign:
        try:
            pixels[0 : geo.n] = colors
            pixels.show()
            return
        except (TypeError, ValueError) as err:
            print("pixel slice assignment unavailable (%s); using per-pixel writes" % err)
            _slice_assign = False
    for i in range(geo.n):
        pixels[i] = colors[i]
    pixels.show()


def blank():
    """Turn the strip off, and remember that we did.

    The frame buffer is cleared too, not just the LEDs: it is what
    /api/frame hands back, so leaving the last picture in it would have the
    page cheerfully animating a tree that is actually dark -- which is
    precisely the sort of disagreement that is baffling to diagnose.
    """
    for i in range(geo.n):
        frame[i] = (0, 0, 0)
    pixels.fill((0, 0, 0))
    pixels.show()


def rebuild_geometry():
    """Re-derive the tree geometry and resize every buffer to match."""
    global geo, frame
    geo.rebuild(cfg)
    if len(frame) != geo.n:
        frame = [(0, 0, 0)] * geo.n
    show.set_geometry(geo)


# --------------------------------------------------------------------------
# Networking
# --------------------------------------------------------------------------
def start_network():
    """Bring up wifi.  Returns (mode, address) and always ends up usable."""
    try:
        wifi.radio.hostname = cfg["hostname"]
    except Exception:
        pass

    if cfg["wifi_mode"] == "sta" and cfg["sta_ssid"]:
        print("Joining wifi network %r ..." % cfg["sta_ssid"])
        try:
            wifi.radio.connect(cfg["sta_ssid"], cfg["sta_password"], timeout=15)
            address = wifi.radio.ipv4_address
            if address is not None:
                print("Joined. Open http://%s/" % address)
                return "sta", str(address)
        except Exception as err:
            print("Could not join (%s); starting own hotspot instead." % err)

    print("Starting hotspot %r ..." % cfg["ap_ssid"])
    wifi.radio.start_ap(ssid=cfg["ap_ssid"], password=cfg["ap_password"])
    wifi.radio.set_ipv4_address_ap(
        ipv4=ipaddress.IPv4Address("192.168.4.1"),
        netmask=ipaddress.IPv4Address("255.255.255.0"),
        gateway=ipaddress.IPv4Address("192.168.4.1"),
    )
    address = wifi.radio.ipv4_address_ap
    print("Hotspot up. Join %r then open http://%s/" % (cfg["ap_ssid"], address))
    return "ap", str(address)


def advertise_mdns():
    try:
        import mdns

        server = mdns.Server(wifi.radio)
        server.hostname = cfg["hostname"]
        server.advertise_service(service_type="_http", protocol="_tcp", port=80)
        print("Also reachable at http://%s.local/" % cfg["hostname"])
    except Exception as err:
        print("mDNS unavailable (%s)" % err)


def connected_clients():
    try:
        return len(wifi.radio.stations_ap)
    except Exception:
        return -1


# --------------------------------------------------------------------------
# The clock, and quiet hours
# --------------------------------------------------------------------------
# There is no battery-backed clock on this board, so on power-up it does not
# know the time.  Any browser that opens the page tells it, which means the
# first phone to connect after a power cut puts it right.  Until something
# does, quiet hours are not applied: a tree dark all evening because it
# thinks it is three in the morning would be far worse than one left on.
clock_minutes = None   # minutes past midnight when the clock was last set
clock_set_at = 0.0     # monotonic reading at that moment
quiet_blanked = False


def set_clock(minutes):
    global clock_minutes, clock_set_at
    minutes = int(minutes) % 1440
    clock_minutes = minutes
    clock_set_at = time.monotonic()
    return minutes


def now_minutes():
    """Minutes past midnight, or None if nobody has said what time it is."""
    if clock_minutes is None:
        return None
    elapsed = (time.monotonic() - clock_set_at) / 60.0
    return int(clock_minutes + elapsed) % 1440


def quiet_now():
    if not cfg["quiet_enabled"]:
        return False
    minutes = now_minutes()
    if minutes is None:
        return False
    return tree.in_quiet_hours(minutes, cfg["quiet_from"], cfg["quiet_to"])


def clock_payload():
    minutes = now_minutes()
    return {
        "known": minutes is not None,
        "minutes": minutes,
        "quiet": quiet_now(),
        "enabled": bool(cfg["quiet_enabled"]),
        "from": cfg["quiet_from"],
        "to": cfg["quiet_to"],
    }


# --------------------------------------------------------------------------
# Captive portal
# --------------------------------------------------------------------------
portal = None          # the DNS server, once the hotspot is up
portal_url = "/"
#: Clients that have seen the tree.  Their phones are told the network is
#: fine from then on, so they stop warning about no internet and stop
#: offering to drop back to mobile data.
satisfied = {}
SATISFIED_FOR = 6 * 3600


def portal_running():
    return portal is not None


def mark_satisfied(request):
    if not portal_running():
        return
    address = request.client_address[0] if request.client_address else None
    if not address:
        return
    now = time.monotonic()
    for old_address in [a for a, until in satisfied.items() if until <= now]:
        satisfied.pop(old_address, None)
    while len(satisfied) >= 16:
        satisfied.pop(min(satisfied, key=lambda a: satisfied[a]), None)
    satisfied[address] = now + SATISFIED_FOR


def is_satisfied(request):
    address = request.client_address[0] if request.client_address else None
    if not address:
        return False
    until = satisfied.get(address)
    return until is not None and time.monotonic() <= until


def is_our_host(request):
    """Is this request addressed to the tree, or to somewhere on the web?"""
    host = (request.headers.get("Host") or "").split(":")[0].lower()
    if not host:
        return True
    return host in (network_address, cfg["hostname"].lower(),
                    cfg["hostname"].lower() + ".local")


def send_to_tree(request):
    """Point a browser at the tree, wherever it thought it was going."""
    return Response(
        request,
        "",
        status=(302, "Found"),
        headers={"Location": portal_url, "Cache-Control": "no-store"},
    )


def portal_fallback(request):
    """Anything with no route of its own, once the hotspot is up."""
    if not portal_running():
        return Response(request, "Not found", status=(404, "Not Found"))

    path = request.path
    if captive.is_probe(path):
        # Before a phone has seen the tree, send it here so the operating
        # system raises its "sign in to this network" page.  Afterwards,
        # tell it what it wants to hear so it settles down and stays put.
        if not is_satisfied(request):
            return send_to_tree(request)
        code, body, content_type = captive.PROBES[path]
        return Response(
            request,
            body,
            status=(code, "OK" if code == 200 else "No Content"),
            content_type=content_type,
            headers={"Cache-Control": "no-store"},
        )

    return send_to_tree(request)


class TreeServer(Server):
    """The HTTP server, plus a last resort that leads back to the tree."""

    #: How long to keep waiting for the rest of a request body.  See
    #: ``_receive_body_bytes`` below for why this exists at all.
    BODY_DEADLINE = 2.0

    def _receive_body_bytes(self, sock, received_body_bytes, content_length):
        """Read the whole body, even if it arrives in fits and starts.

        The stock version gives up on the first socket timeout, which is
        fine with its own one-second timeout but not with ours.  We run a
        quarter-second timeout so that a phone which opens a connection and
        then stalls cannot freeze the tree -- but a frame for a 600-light
        tree is 1800 bytes, which a phone sends in several TCP segments, and
        a quarter-second gap between two of them is an ordinary thing on
        wifi.  The stock loop treats that gap as the end of the body and
        hands back a truncated frame, which ``/api/frame`` then rejects.
        The phone's own preview carries on animating regardless, so the tree
        sits there running its idle show while the page looks perfectly
        healthy -- exactly the sort of disagreement that is miserable to
        diagnose.

        So: a timeout is a quiet moment, and we keep waiting through it.
        Only the phone actually hanging up (a zero-length read) or the
        deadline ends it.
        """
        deadline = time.monotonic() + self.BODY_DEADLINE
        while len(received_body_bytes) < content_length:
            if time.monotonic() > deadline:
                break
            try:
                length = sock.recv_into(self._buffer, len(self._buffer))
            except Exception:
                continue          # a quiet moment, not the end of the body
            if not length:
                break             # the phone hung up
            received_body_bytes += self._buffer[:length]
        return received_body_bytes[:content_length]

    def _find_handler(self, method, path):
        handler = Server._find_handler(self, method, path)
        if handler is not None:
            return handler
        if method in ("GET", "HEAD"):
            return portal_fallback
        return None


# --------------------------------------------------------------------------
# Boot
# --------------------------------------------------------------------------
build_pixels()
# Brief startup blink so you can see the strip is alive.
pixels[0] = (40, 0, 0)
pixels.show()
time.sleep(0.3)
blank()

controls = button_driver.Buttons(cfg)
if controls.active:
    print("Buttons wired: %s" % ", ".join(sorted(controls.pins.keys())))
for warning in controls.warnings:
    print("Button warning -- %s" % warning)

network_mode, network_address = start_network()
advertise_mdns()

#: The web app is built into a single compressed file by tools/build.py, so
#: opening the page is one request instead of six.  Everything after that is
#: an API call.  The board serves no other file: there is no directory to
#: walk and nothing to leak.
PAGE = "/index.html.gz"
PAGE_ROOT = "/www"


def _page_etag():
    """A tag that changes when the page does, so browsers can cache it.

    tools/build.py writes it next to the bundle.  The board's working
    directory is the root of the drive, but the simulator's is not, so both
    spellings are tried.
    """
    for path in (PAGE_ROOT + PAGE + ".etag", (PAGE_ROOT + PAGE).lstrip("/") + ".etag"):
        try:
            with open(path, "r") as handle:
                tag = handle.read().strip()[:32]
            if tag:
                return '"' + tag + '"'
        except OSError:
            continue
    return '"dev"'


PAGE_ETAG = _page_etag()

pool = socketpool.SocketPool(wifi.radio)

portal_url = "http://%s/" % network_address
if cfg["captive_portal"] and network_mode == "ap":
    try:
        portal = captive.CaptiveDNS(pool, network_address)
        print("Captive portal on: every address leads to the tree")
    except Exception as err:
        # Not fatal: without it people simply type the address themselves.
        print("Captive portal unavailable (%s); the tree still works" % err)
        portal = None
elif cfg["captive_portal"]:
    print("Captive portal off: only runs on the board's own hotspot")

server = TreeServer(pool, None, debug=False)
server.request_buffer_size = 2048
# The server is synchronous: nothing is rendered while a request is being
# served, and the stock one-second timeout means a phone that opens a
# connection and then stalls would freeze the tree for a whole second.
server.socket_timeout = 0.25


# --------------------------------------------------------------------------
# Admin login
# --------------------------------------------------------------------------
#: How long a login lasts before you have to sign in again.
SESSION_TTL = 12 * 3600
#: Failed attempts before the login is held shut for a while.
MAX_FAILURES = 5
LOCKOUT = 60.0

sessions = {}
login_failures = []
locked_until = 0.0


def _cookie(request, name):
    try:
        return (request.cookies or {}).get(name)
    except Exception:
        return None


def is_authed(request):
    token = _cookie(request, "tree_session")
    if not token:
        return False
    expires = sessions.get(token)
    if expires is None:
        return False
    if time.monotonic() > expires:
        sessions.pop(token, None)
        return False
    return True


def start_session():
    """Mint a session token, dropping any that have expired."""
    now = time.monotonic()
    for token in [t for t, expires in sessions.items() if expires <= now]:
        sessions.pop(token, None)
    # A handful of devices is plenty; the oldest is dropped beyond that.
    while len(sessions) >= 8:
        oldest = min(sessions, key=lambda t: sessions[t])
        sessions.pop(oldest, None)
    token = pwhash.random_hex(24)
    sessions[token] = now + SESSION_TTL
    return token


def session_cookie(token, clear=False):
    if clear:
        return "tree_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
    return (
        "tree_session=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
        % (token, SESSION_TTL)
    )


def deny(request):
    """The response for an admin-only route without a login."""
    return JSONResponse(
        request,
        {"error": "admin login required", "authed": False},
        status=(401, "Unauthorized"),
    )


# --------------------------------------------------------------------------
# Physical buttons
# --------------------------------------------------------------------------
def stop_onboard_game():
    global onboard_game
    onboard_game = None


def start_onboard_game(now):
    """Start Snake on the board itself, played with the buttons."""
    global onboard_game, mode
    onboard_game = snake_game.Snake(
        geo, cfg["cols"], cfg["snake_wrap"] != "ring", cfg["snake_difficulty"]
    )
    onboard_game.reset(now)
    mode = MODE_GAME
    set_brightness(cfg["brightness"])


def next_pattern(offset, now):
    global config_dirty
    current = patterns.NAMES.index(show.name) if show.name in patterns.NAMES else 0
    show.set_pattern(patterns.NAMES[(current + offset) % len(patterns.NAMES)], now)
    cfg["idle_pattern"] = show.name
    config_dirty = True


def nudge_brightness(step):
    global config_dirty
    value = cfg["idle_brightness"] + step
    cfg["idle_brightness"] = min(1.0, max(0.02, value))
    set_brightness(cfg["idle_brightness"])
    config_dirty = True


def handle_buttons(now):
    """Read the buttons and act on them.

    While a phone is driving the tree the presses are only queued, so the web
    app can use them as a handheld controller for its own games.  The rest of
    the time they drive the board directly.
    """
    global mode, cycle_started_at, last_render_at, last_test_at

    if controls is None or not controls.active:
        return

    for label, kind in controls.poll(now):
        if kind == "release":
            continue

        # Always queue the press for the web app to collect.
        if kind in ("press", "repeat"):
            input_queue.append((now, label))
            if len(input_queue) > 24:
                del input_queue[0]

        if mode == MODE_LIVE:
            continue  # the phone is in charge; it will read the queue

        if onboard_game is not None:
            if kind in ("press", "repeat") and label != "select":
                onboard_game.input(label)
            elif label == "select" and kind == "press":
                onboard_game.reset(now)
            elif label == "select" and kind == "hold":
                stop_onboard_game()
                mode = MODE_IDLE
                cycle_started_at = now
                set_brightness(cfg["idle_brightness"])
            continue

        if mode == MODE_TEST:
            # Any press leaves a calibration pattern and goes back to idle.
            mode = MODE_IDLE
            cycle_started_at = now
            set_brightness(cfg["idle_brightness"])
            continue

        if label == "select":
            if kind == "press":
                start_onboard_game(now)
            elif kind == "hold":
                mode = MODE_TEST
                last_test_at = now
                blank()
        elif kind in ("press", "repeat"):
            if label == "left":
                next_pattern(-1, now)
            elif label == "right":
                next_pattern(1, now)
            elif label == "up":
                nudge_brightness(0.05)
            elif label == "down":
                nudge_brightness(-0.05)
            last_render_at = 0.0


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------
def state_payload(authed=False):
    return {
        "authed": bool(authed),
        "guest_keys": list(tree.GUEST_KEYS),
        "mode": mode,
        "clients": connected_clients(),
        "network": {
            "mode": network_mode,
            "address": network_address,
            "hostname": cfg["hostname"],
        },
        "config": tree.public_config(cfg, authed),
        "persisted": config_persisted,
        "patterns": [{"id": name, "label": label} for name, label in patterns.CATALOGUE],
        "palettes": sorted(patterns.PALETTES.keys()),
        "restart_keys": list(tree.RESTART_KEYS),
        "uptime": int(time.monotonic()),
        "free_memory": gc.mem_free(),
        "buttons": {
            "active": controls.active if controls else False,
            "wired": sorted(controls.pins.keys()) if controls else [],
            "warnings": controls.warnings if controls else [],
            "labels": list(button_driver.LABELS),
        },
        "onboard_game": onboard_game is not None,
        "clock": clock_payload(),
        "portal": {
            "running": portal_running(),
            "answered": portal.answered if portal else 0,
            "satisfied": len(satisfied),
        },
        "fps_actual": round(frames_per_second, 1),
    }


@server.route("/")
def route_index(request: Request):
    """The whole web app, in one compressed response."""
    # Typed google.com and landed here?  Send them to the tree's own
    # address, so the app always runs on one origin and the admin session
    # cookie is not scattered across every hostname a guest tries.
    if portal_running() and not is_our_host(request):
        return send_to_tree(request)

    # They have the page now, so their phone can stop warning about there
    # being no internet.
    mark_satisfied(request)

    # Already in the browser's cache?  Then this costs a couple of hundred
    # bytes instead of thirty kilobytes, and the strip keeps animating.
    if request.headers.get("If-None-Match") == PAGE_ETAG:
        return Response(
            request,
            "",
            status=(304, "Not Modified"),
            headers={"ETag": PAGE_ETAG, "Cache-Control": "no-cache"},
        )

    if "gzip" not in request.headers.get("Accept-Encoding", "").lower():
        return Response(
            request,
            "This page is served compressed; use a browser that accepts gzip.",
            status=(406, "Not Acceptable"),
        )

    return FileResponse(
        request,
        filename=PAGE,
        root_path=PAGE_ROOT,
        content_type="text/html",
        buffer_size=2048,
        headers={
            "Content-Encoding": "gzip",
            "ETag": PAGE_ETAG,
            "Cache-Control": "no-cache",
        },
    )


@server.route("/favicon.ico")
def route_favicon(request: Request):
    return Response(request, "", status=(204, "No Content"))


@server.route("/api/state")
def route_state(request: Request):
    return JSONResponse(request, state_payload(is_authed(request)))


@server.route("/api/geometry")
def route_geometry(request: Request):
    return JSONResponse(request, geo.describe())


@server.route("/api/time", POST)
def route_time(request: Request):
    """Tell the board what time it is.

    Open to any device on purpose: the board cannot know the time on its
    own, and the point is that whichever phone opens the page first after a
    power cut sets it right without anyone thinking about it.  *When* the
    tree sleeps is a different matter and stays behind the admin login.
    """
    payload = body_json(request)
    try:
        minutes = int(payload.get("minutes"))
    except (TypeError, ValueError):
        return JSONResponse(
            request, {"error": "minutes past midnight, please"}, status=(400, "Bad Request")
        )
    set_clock(minutes)
    return JSONResponse(request, {"clock": clock_payload()})


@server.route("/api/login", POST)
def route_login(request: Request):
    """Sign in to the admin settings."""
    global locked_until

    now = time.monotonic()
    if now < locked_until:
        return JSONResponse(
            request,
            {"error": "too many attempts, wait a moment", "retry_in": int(locked_until - now)},
            status=(429, "Too Many Requests"),
        )

    payload = body_json(request)
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))

    email_ok = pwhash.constant_time_equals(email, cfg["admin_email"].strip().lower())
    password_ok = pwhash.verify_password(
        password, cfg["admin_salt"], cfg["admin_hash"], cfg["admin_rounds"]
    )

    # Both are always checked, and the reason is never given away: a wrong
    # address and a wrong password look exactly the same from outside.
    if not (email_ok and password_ok):
        login_failures.append(now)
        while login_failures and now - login_failures[0] > 300:
            login_failures.pop(0)
        if len(login_failures) >= MAX_FAILURES:
            locked_until = now + LOCKOUT
            del login_failures[:]
        return JSONResponse(
            request, {"error": "wrong email or password"}, status=(401, "Unauthorized")
        )

    del login_failures[:]
    rehash_if_needed(password)
    token = start_session()
    return JSONResponse(
        request,
        {"authed": True},
        headers={"Set-Cookie": session_cookie(token)},
    )


def rehash_if_needed(password):
    """Re-stretch the stored hash to suit this board.

    The shipped hash uses few rounds so it verifies on any build.  Once we
    know whether this one has a native hashlib, store a hash at the round
    count that suits it.
    """
    global config_persisted
    if cfg["admin_rounds"] == pwhash.ROUNDS:
        return
    try:
        salt = pwhash.random_hex(16)
        digest, rounds = pwhash.hash_password(password, salt)
        cfg["admin_salt"] = salt
        cfg["admin_hash"] = digest
        cfg["admin_rounds"] = rounds
        config_persisted = tree.save_config(cfg)
    except Exception as err:  # pragma: no cover
        print("could not re-hash the admin password:", err)


@server.route("/api/logout", POST)
def route_logout(request: Request):
    token = _cookie(request, "tree_session")
    if token:
        sessions.pop(token, None)
    return JSONResponse(
        request,
        {"authed": False},
        headers={"Set-Cookie": session_cookie(None, clear=True)},
    )


@server.route("/api/password", POST)
def route_password(request: Request):
    """Change the admin email or password.  Requires being signed in."""
    global config_persisted

    if not is_authed(request):
        return deny(request)

    payload = body_json(request)
    current = str(payload.get("current", ""))
    if not pwhash.verify_password(
        current, cfg["admin_salt"], cfg["admin_hash"], cfg["admin_rounds"]
    ):
        return JSONResponse(
            request, {"error": "current password is wrong"}, status=(401, "Unauthorized")
        )

    email = str(payload.get("email", "")).strip()
    new_password = str(payload.get("password", ""))
    if email:
        cfg["admin_email"] = email[:64]
    if new_password:
        if len(new_password) < 8:
            return JSONResponse(
                request,
                {"error": "use at least 8 characters"},
                status=(400, "Bad Request"),
            )
        salt = pwhash.random_hex(16)
        digest, rounds = pwhash.hash_password(new_password, salt)
        cfg["admin_salt"] = salt
        cfg["admin_hash"] = digest
        cfg["admin_rounds"] = rounds
        # Every other device is signed out when the password changes.
        token = _cookie(request, "tree_session")
        keep = sessions.get(token)
        sessions.clear()
        if token and keep:
            sessions[token] = keep

    config_persisted = tree.save_config(cfg)
    return JSONResponse(request, {"ok": True, "persisted": config_persisted})


@server.route("/api/input")
def route_input(request: Request):
    """Button presses waiting to be used as a controller by the web app.

    Each call drains the queue.  Presses older than a couple of seconds are
    dropped rather than replayed, so a page that reconnects does not get a
    burst of stale input.
    """
    now = time.monotonic()
    presses = [label for when, label in input_queue if now - when < INPUT_TTL]
    del input_queue[:]
    return JSONResponse(request, {"presses": presses, "mode": mode})


@server.route("/api/config", POST)
def route_config(request: Request):
    """Apply (and try to save) a partial config update."""
    global config_persisted

    authed = is_authed(request)
    incoming = body_json(request)
    changes = tree.sanitise(incoming)

    # A guest may change what the tree is playing, not how it is built.
    if not authed:
        blocked = [key for key in changes if key not in tree.GUEST_KEYS]
        if blocked or incoming.get("interpolate_front"):
            return JSONResponse(
                request,
                {
                    "error": "admin login required to change the setup",
                    "blocked": sorted(blocked),
                    "authed": False,
                },
                status=(401, "Unauthorized"),
            )

    restart_needed = any(
        key in changes and changes[key] != cfg[key] for key in tree.RESTART_KEYS
    )
    cfg.update(changes)

    if incoming.get("interpolate_front"):
        cfg["front"] = tree.interpolate_front(cfg["front"], cfg["calibrated"])

    if any(key in changes for key in tree.BUTTON_KEYS):
        controls.configure(cfg)

    build_pixels()
    rebuild_geometry()
    if onboard_game is not None:
        stop_onboard_game()
    if cfg["idle_pattern"] != show.name:
        show.set_pattern(cfg["idle_pattern"], time.monotonic())
    set_brightness(cfg["idle_brightness"] if mode == MODE_IDLE else cfg["brightness"])

    config_persisted = tree.save_config(cfg)
    payload = state_payload(authed)
    payload["restart_needed"] = restart_needed
    return JSONResponse(request, payload)


@server.route("/api/frame")
def route_read_frame(request: Request):
    """The frame the tree is showing right now, so the web page can mirror it.

    Polled by the browser while the board is running its own idle show.
    """
    global _readback
    if _readback is None or len(_readback) != geo.n * 3:
        _readback = bytearray(geo.n * 3)
    flat = _readback
    for i in range(geo.n):
        color = frame[i]
        at = i * 3
        flat[at] = color[0]
        flat[at + 1] = color[1]
        flat[at + 2] = color[2]
    return JSONResponse(request, {"mode": mode, "hex": binascii.hexlify(flat).decode()})


@server.route("/api/frame", POST)
def route_frame(request: Request):
    """Accept a full frame of RGB bytes from a connected phone.

    The body is either ``3 * num_pixels`` raw bytes, or the same data as a
    hex string (handy for testing with curl).
    """
    global mode, last_frame_at

    body = request.body or b""
    expected = geo.n * 3

    # Raw binary is exactly three bytes per pixel; a hex body (handy from
    # curl) is exactly six characters per pixel.  Anything else is decoded as
    # best we can and rejected if it makes no sense at all.
    if len(body) == expected:
        data = body
    else:
        try:
            data = binascii.unhexlify(body.strip())
        except Exception:
            data = body if len(body) % 3 == 0 else b""

    count = min(geo.n, len(data) // 3)
    if count == 0:
        return JSONResponse(request, {"error": "bad frame", "pixels": 0},
                            status=(400, "Bad Request"))

    for i in range(count):
        at = i * 3
        frame[i] = (data[at], data[at + 1], data[at + 2])
    # A complete frame says what the whole tree should look like, so anything
    # it does not mention is off.  A short one is a frame that lost its tail
    # on the way -- blanking the rest would flash the top of the tree dark on
    # every stutter, so what is already there stays until a full frame says
    # otherwise.
    if count == geo.n:
        for i in range(count, geo.n):
            frame[i] = (0, 0, 0)

    if onboard_game is not None:
        stop_onboard_game()
    mode = MODE_LIVE
    last_frame_at = time.monotonic()
    set_brightness(cfg["brightness"])
    push(frame)

    # Hand back any button presses on the same round trip: a phone that is
    # driving the tree would otherwise have to poll for them separately, and
    # every extra request is time the strip spends not being updated.
    presses = [label for when, label in input_queue if last_frame_at - when < INPUT_TTL]
    del input_queue[:]
    # ``pixels`` lets the page tell a frame that landed whole from one that
    # arrived short, which is otherwise invisible from the other end.
    return JSONResponse(request, {"presses": presses, "pixels": count})


@server.route("/api/mode", POST)
def route_mode(request: Request):
    """Switch between the idle show and live (phone-driven) mode."""
    global mode, cycle_started_at

    wanted = body_json(request).get("mode", MODE_IDLE)

    if wanted == MODE_IDLE:
        if onboard_game is not None:
            stop_onboard_game()
        mode = MODE_IDLE
        cycle_started_at = time.monotonic()
        set_brightness(cfg["idle_brightness"])
    elif wanted == "off":
        mode = MODE_TEST
        blank()
    return JSONResponse(request, {"mode": mode})


@server.route("/api/test", POST)
def route_test(request: Request):
    """Admin helpers: calibration dot, front line, ring walk, markers."""
    global mode, last_test_at, config_persisted

    if not is_authed(request):
        return deny(request)

    payload = body_json(request)
    kind = payload.get("kind", "off")
    loop = int(payload.get("loop", 0)) % geo.turns
    index = int(payload.get("index", 0))

    if onboard_game is not None:
        stop_onboard_game()
    mode = MODE_TEST
    last_test_at = time.monotonic()
    set_brightness(cfg["brightness"])

    for i in range(geo.n):
        frame[i] = (0, 0, 0)

    if kind == "calibrate":
        # Dim outline of the loop being calibrated plus one bright pixel you
        # drag around with the slider until it points at the front.
        count = geo.counts[loop]
        start = geo.starts[loop]
        for j in range(count):
            frame[start + j] = (10, 6, 0)
        frame[start + (index % count)] = (255, 255, 255)
        if payload.get("save"):
            cfg["front"][loop] = (index % count) / count
            cfg["calibrated"][loop] = True
            if payload.get("interpolate"):
                cfg["front"] = tree.interpolate_front(cfg["front"], cfg["calibrated"])
            rebuild_geometry()
            config_persisted = tree.save_config(cfg)
    elif kind == "front_line":
        # One pixel per loop, all at angle 0.  A correct calibration makes
        # these line up as a straight vertical line at the front.
        for k in range(geo.turns):
            frame[geo.front_pixel(k)] = (255, 255, 255)
    elif kind == "loop":
        for i in geo.loop_pixels(loop):
            frame[i] = (0, 180, 255)
        frame[geo.front_pixel(loop)] = (255, 60, 0)
    elif kind == "markers":
        # Every 10th pixel white, every 50th red: handy for counting.
        for i in range(0, geo.n, 10):
            frame[i] = (90, 90, 90)
        for i in range(0, geo.n, 50):
            frame[i] = (255, 0, 0)
    elif kind == "quadrants":
        # Front red, right green, back blue, left yellow: checks the wind
        # direction and the global rotation at a glance.
        colors = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 200, 0))
        for i in range(geo.n):
            frame[i] = colors[(geo.u[i] + 32) // 64 & 3]

    push(frame)
    return JSONResponse(
        request,
        {
            "mode": mode,
            "kind": kind,
            "loop": loop,
            "count": geo.counts[loop],
            "front": [round(x, 4) for x in cfg["front"]],
            "calibrated": cfg["calibrated"],
            "persisted": config_persisted,
        },
    )


@server.route("/api/restart", POST)
def route_restart(request: Request):
    if not is_authed(request):
        return deny(request)

    import supervisor

    supervisor.reload()
    return JSONResponse(request, {"restarting": True})


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------
def poll_portal(limit=4):
    """Answer any waiting DNS queries.  Returns how many were handled.

    Separated from the loop below so the simulator drives the same code
    rather than growing its own copy of it.
    """
    if portal is None:
        return 0
    handled = 0
    try:
        # Drain a few at a time: several phones probing at once should not
        # take several passes of the loop to answer.
        for _ in range(limit):
            if not portal.poll():
                break
            handled += 1
    except Exception as err:
        print("dns error:", err)
    return handled


def step(now):
    """One pass of the animation side of the main loop.

    Separated from the ``while`` below so it can be exercised off-hardware
    (see tools/test_firmware.py).
    """
    global mode, cycle_started_at, last_render_at, config_dirty, last_config_save
    global frames_shown, frames_window_at, frames_per_second, quiet_blanked

    if now - frames_window_at >= 1.0:
        frames_per_second = frames_shown / (now - frames_window_at)
        frames_shown = 0
        frames_window_at = now

    handle_buttons(now)

    # Button-driven changes are written to flash well after the last one.
    if config_dirty and now - last_config_save > CONFIG_SAVE_DELAY:
        config_dirty = False
        last_config_save = now
        tree.save_config(cfg)

    if mode == MODE_GAME and onboard_game is not None:
        if now - last_render_at >= 1.0 / cfg["fps"]:
            last_render_at = now
            onboard_game.tick(now, frame)
            push(frame)
        return

    # Hand control back to the idle show once the phone stops sending.
    if mode == MODE_LIVE and now - last_frame_at > LIVE_TIMEOUT:
        mode = MODE_IDLE
        cycle_started_at = now
        set_brightness(cfg["idle_brightness"])
    elif mode == MODE_TEST and now - last_test_at > TEST_TIMEOUT:
        mode = MODE_IDLE
        cycle_started_at = now
        set_brightness(cfg["idle_brightness"])

    if mode != MODE_IDLE:
        return

    # Quiet hours only stop the tree lighting itself up.  Somebody who opens
    # the app and plays, or presses the buttons, still gets lights -- they
    # are plainly there and meant to.  When they stop, it goes dark again
    # rather than returning to the idle show.
    if quiet_now():
        if not quiet_blanked:
            quiet_blanked = True
            blank()
        return
    if quiet_blanked:
        quiet_blanked = False
        last_render_at = 0.0

    if now - last_render_at < 1.0 / cfg["fps"]:
        return
    last_render_at = now

    if cfg["idle_cycle"] and now - cycle_started_at >= cfg["idle_cycle_secs"]:
        cycle_started_at = now
        current = patterns.NAMES.index(show.name) if show.name in patterns.NAMES else 0
        show.set_pattern(patterns.NAMES[(current + 1) % len(patterns.NAMES)], now)
        cfg["idle_pattern"] = show.name

    show.render(frame, now)
    push(frame)


def run():
    global cycle_started_at

    server.start(network_address, port=80)
    cycle_started_at = time.monotonic()
    gc.collect()
    print("Ready. %d pixels, %d loops: %s" % (geo.n, geo.turns, geo.counts))

    while True:
        # Step on both sides of the poll: serving a request blocks, so this
        # keeps the strip updating even while a phone is talking to us.
        step(time.monotonic())
        try:
            server.poll()
        except Exception as err:  # keep the lights on even if a client misbehaves
            print("server error:", err)
        poll_portal()
        try:
            step(time.monotonic())
        except Exception as err:  # a render bug must not take the tree down
            print("render error:", err)


if __name__ == "__main__":
    run()
