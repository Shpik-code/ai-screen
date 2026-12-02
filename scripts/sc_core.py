"""Core of screenctl: config, state, log, targets, coordinates, the stop checks and the pointer.

No Pillow here: commands that do not make images stay fast.
"""

import json
import os
import random
import re
import sys
import time

from sc_common import Denied, Fail
import sc_i18n
from sc_i18n import T

VERSION = "2.3.1"
IS_WIN = sys.platform == "win32"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = (os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "screenctl") if IS_WIN
             else os.path.expanduser("~/.cache/screenctl"))
SHOT_DIR = os.path.join(STATE_DIR, "shots")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
LOG_FILE = os.path.join(STATE_DIR, "actions.log")
PAUSE_FILE = os.path.join(STATE_DIR, "paused")            # exists = the user stopped the agent
OVERLAY_STATUS = os.path.join(STATE_DIR, "overlay.status")  # heartbeat of the frame/hotkey process
ASKING_DIR = os.path.join(STATE_DIR, "asking")             # one marker per permission request on screen
REQUEST_FILE = os.path.join(STATE_DIR, "request.json")
ANSWER_FILE = os.path.join(STATE_DIR, "answer.json")
APP_ALIVE = os.path.join(STATE_DIR, "app.alive")


def user_config_path():
    """Per-user settings file for installs without a config.json next to the scripts (pip/uvx)."""
    if IS_WIN:
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "ai-screen", "config.json")


def config_path():
    """$SCREENCTL_CONFIG, else <skill folder>/config.json if it exists (folder installs), else the user file."""
    env = os.environ.get("SCREENCTL_CONFIG")
    if env:
        return env
    beside = os.path.join(os.path.dirname(HERE), "config.json")
    return beside if os.path.exists(beside) else user_config_path()


CONFIG_FILE = config_path()
# what the user changes in the app goes to their own file, never into the skill folder: a git checkout
# of the skill then stays clean and `git pull` keeps working; it is read on top of CONFIG_FILE
SETTINGS_FILE = os.environ.get("SCREENCTL_CONFIG") or user_config_path()

KEEP_SHOTS = 40
DEFAULT_MAX_SIDE = 1280  # ~1.2k vision tokens for a full window; --max raises it
FAILSAFE_PX = 3
SPEED_KEYS = ("mouse_speed", "scroll_speed", "typing_speed")
MAX_CLICK_COUNT, MAX_REPEAT, MAX_SCROLL, MAX_TYPE = 3, 20, 30, 5000
APP_TITLES = ("ai-screen", "AI agent asks for a screen action", "ИИ-агент просит действие на экране")

# combos that leave the target or reach the shell: never sent by the agent
MAX_GLIDE_S = 2.0
DENIED_COMBOS = [{"alt_l", "tab"}, {"alt_l", "f4"}, {"alt_l", "escape"}, {"control_l", "escape"},
                 {"control_l", "shift_l", "escape"}, {"control_l", "alt_l", "delete"},
                 {"control_l", "alt_l", "backspace"},  # X "terminate": kills the whole session
                 {"control_l", "alt_l", "escape"},     # xkill / restart the desktop shell
                 {"control_l", "alt_l", "t"},          # opens a terminal outside the target
                 {"control_l", "alt_l", "l"},          # locks the screen
                 {"alt_l", "f1"}, {"alt_l", "f2"},     # main menu / "run a command" dialog
                 {"alt_l", "space"}, {"alt_l", "f7"}, {"alt_l", "f8"},  # window menu, move, resize
                 {"control_l", "alt_l", "left"}, {"control_l", "alt_l", "right"},  # other workspace
                 {"control_l", "alt_l", "up"}, {"control_l", "alt_l", "down"}]
DENIED_COMBOS += [{"control_l", "alt_l", f"f{i}"} for i in range(1, 13)]  # switch to a text console
# system keys of keyboards/laptops: power, sleep, log off, terminal, … never sent by the agent
DENIED_KEY_PREFIXES = ("xf86", "super", "hyper", "win")


# ---------------------------------------------------------------- config / state / log

def makedirs(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    if not IS_WIN:
        try:  # an existing folder from an older version may be readable by other users of the machine
            if os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o700)
        except OSError:
            pass


def harden_state_dir():
    """Screenshots and the log are the user's screen: only the user may read them (Linux/macOS).

    Windows keeps %LOCALAPPDATA% per user already. Older versions created the folder 0775
    and the files 0664; fix that once, and make everything new 0600 via the umask.
    """
    if IS_WIN:
        return
    os.umask(0o077)
    for d in (STATE_DIR, SHOT_DIR, ASKING_DIR):
        try:
            if not os.path.isdir(d):
                continue
            if os.stat(d).st_mode & 0o077:
                os.chmod(d, 0o700)
            for name in os.listdir(d):  # the files too, even if the folder was fixed earlier
                p = os.path.join(d, name)
                if os.path.isfile(p) and not os.path.islink(p) and os.stat(p).st_mode & 0o077:
                    os.chmod(p, 0o600)
        except OSError:
            pass


def load_config():
    cfg = {"confirm": "window", "session_minutes": 10, "dialog_timeout_s": 120, "mouse_glide": True,
           "stop_hotkey": "ctrl+alt+q", "overlay_idle_minutes": 10}
    for path in dict.fromkeys((CONFIG_FILE, SETTINGS_FILE)):  # the skill's file, then the user's changes
        try:
            with open(path, encoding="utf-8-sig") as f:  # PowerShell 5 writes a BOM
                raw = json.load(f)
            if isinstance(raw, dict):
                cfg.update(raw)
        except (OSError, ValueError):
            pass
    # there is deliberately no value that turns confirmation, the frame or the stop hotkey off
    cfg["overlay"] = True
    cfg["app_prompts"] = True
    if cfg["confirm"] not in ("window", "each", "session"):
        cfg["confirm"] = "each"  # unknown value: fall back to the strictest mode
    for key, lo, hi, default in (("session_minutes", 1, 120, 10), ("dialog_timeout_s", 10, 600, 120),
                                 ("overlay_idle_minutes", 1, 240, 10), ("pause_expire_hours", 0, 168, 0)):
        try:
            cfg[key] = max(lo, min(int(cfg.get(key, default)), hi))
        except (TypeError, ValueError):
            cfg[key] = default
    for k in SPEED_KEYS:  # the user's sliders in the app: x0.25 .. x4
        try:
            cfg[k] = max(0.25, min(float(cfg.get(k, 1.0)), 4.0))
        except (TypeError, ValueError):
            cfg[k] = 1.0
    if not isinstance(cfg.get("stop_hotkey"), str) or not cfg["stop_hotkey"].strip():
        cfg["stop_hotkey"] = "ctrl+alt+q"
    cfg.setdefault("overlay_style", "cosmic")
    if cfg.get("language") not in ("auto", "en", "ru"):
        cfg["language"] = "auto"
    # background mode (browser extension, no mouse): only the user turns it on, in the app
    cfg["background_mode"] = cfg.get("background_mode") is True
    sc_i18n.configure(cfg["language"])
    return cfg


def _retry(fn, tries=25):
    """Windows: a file another process has open cannot be replaced or opened for a moment."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.01 + 0.01 * i)


def load_state():
    def read():
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    try:
        st = _retry(read)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(st):
    makedirs(STATE_DIR)
    tmp = f"{STATE_FILE}.{os.getpid()}.{random.randrange(1 << 30):x}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, ensure_ascii=False)
    try:
        _retry(lambda: os.replace(tmp, STATE_FILE))
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def clean_log_text(msg):
    """One action = one line: nothing on the screen or in an argument can forge a log entry."""
    return str(msg).replace("\r", " ").replace("\n", " ⏎ ")


def log(msg):
    makedirs(STATE_DIR)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + clean_log_text(msg) + "\n")


def pause_info(st=None):
    """{"since": unix time or None, "who": "hotkey" | "panel" | …} while the agent is stopped, else None."""
    try:
        with open(PAUSE_FILE, encoding="utf-8") as f:
            parts = f.read().split(None, 1)
    except FileNotFoundError:
        if (st if st is not None else load_state()).get("paused"):
            return {"since": None, "who": "?"}
        return None
    except OSError:
        return {"since": None, "who": "?"}  # unreadable but there: still a stop
    try:
        since = float(parts[0])
    except (IndexError, ValueError):
        since = None
    return {"since": since, "who": parts[1].strip() if len(parts) > 1 else "?"}


def _ago(seconds):
    m = int(seconds // 60)
    if m < 60:
        return f"{m} min"
    h = m // 60
    return f"{h} h {m % 60} min" if h < 48 else f"{h // 24} days"


def pause_reason(info):
    """`with the stop hotkey on 30.11 at 22:42 (17 h ago)`: how and when the user stopped the agent."""
    how = {"hotkey": "with the stop hotkey", "panel": 'with the "Emergency stop" button in the ai-screen app'
           }.get(info.get("who"), f"({info.get('who') or 'unknown'})")
    since = info.get("since")
    if not since:
        return how
    when = time.strftime("%d.%m at %H:%M", time.localtime(since))
    return f"{how} on {when} ({_ago(max(0, time.time() - since))} ago)"


def is_paused(st=None):
    info = pause_info(st)
    if not info:
        return False
    hours = load_config().get("pause_expire_hours", 0)
    if hours and info["since"] and time.time() - info["since"] > hours * 3600:
        try:  # the user chose stops that lift themselves after so many hours
            set_paused(False, "expired")
            log(f"stop lifted by itself after {hours} h (pause_expire_hours): it was set {pause_reason(info)}")
            return False
        except OSError:
            return True
    return True


def set_paused(on, who):
    """The stop (hotkey, panel) or `resume`. The flag file is created or removed, never rewritten."""
    makedirs(STATE_DIR)
    if on:
        with open(PAUSE_FILE, "w") as f:
            f.write(f"{time.time()} {who}\n")
    else:
        try:
            os.remove(PAUSE_FILE)
        except FileNotFoundError:
            pass
    try:
        st = load_state()
        st["paused"] = bool(on)
        if on:
            st["active_until"] = 0
            st.pop("highlight", None)
            st.pop("grant", None)  # after a stop the agent has to ask for the window again
            st.pop("grant_pending", None)
        save_state(st)
    except OSError:
        if not on:
            raise  # the flag file alone keeps a stop in force; a resume must clear both


def safe_regex(pattern):
    try:
        return re.compile(pattern, re.I)
    except re.error:
        return re.compile(re.escape(pattern), re.I)


def wayland_note():
    """Under Wayland, X11 reaches only XWayland apps: native windows look black and miss the input."""
    if not IS_WIN and os.environ.get("XDG_SESSION_TYPE") == "wayland":
        return ("this is a Wayland session: only apps running through XWayland can be seen and driven; for "
                "everything, log in with «Ubuntu on Xorg» / «GNOME on Xorg» / «Plasma (X11)» (gear on the login screen)")
    return None


def get_backend():
    if IS_WIN:
        import sc_win
        return sc_win.Backend()
    if sys.platform.startswith(("linux", "freebsd", "openbsd")):
        if not os.environ.get("DISPLAY"):
            raise Fail("no X11 DISPLAY (Wayland-only sessions are not supported)")
        try:
            import sc_x11
        except ImportError as e:
            raise Fail(f"python-xlib is missing ({e}). Install: sudo apt install python3-xlib "
                       "or python3 -m pip install --user python-xlib")
        return sc_x11.Backend()
    raise Fail(f"unsupported platform {sys.platform} (Linux X11 and Windows only)")


# ---------------------------------------------------------------- context

class Ctx:
    def __init__(self, be, st, cfg):
        self.be, self.st, self.cfg = be, st, cfg
        self.sx, self.sy, self.sw, self.sh = be.screen_rect()
        self.approved_by = None  # "grant" or "user", set by the gate

    # keys a command may write; everything else on disk (the user's pause, a running
    # highlight) is kept even though this process loaded the state before it was set
    OWN = ("target", "last_shot", "max_side", "grant", "grant_pending", "active_until", "highlight",
           "agent_pointer", "thumb")
    GRANT_KEYS = ("grant", "grant_pending")

    def save(self):
        disk = load_state()
        paused = is_paused(disk)
        for k in self.OWN:
            if paused and k in self.GRANT_KEYS:
                disk.pop(k, None)  # a stop pressed meanwhile wins over what this process remembers
            elif k in self.st:
                disk[k] = self.st[k]
            else:
                disk.pop(k, None)
        save_state(disk)


class Plan:
    """What a command will do: shown to the user first, run only after approval."""

    def __init__(self, text, run, points=(), select=False, label="", target=None):
        self.text, self.run, self.points, self.select, self.label = text, run, list(points), select, label
        self.target = target  # what the request is about, when it is not the current target (select)


def probe_ctx(c, target):
    probe = Ctx.__new__(Ctx)
    probe.__dict__.update(c.__dict__)
    probe.st = dict(c.st, target=target)
    return probe


# ---------------------------------------------------------------- targets

def window_target(c, wid):
    """A window target with the identity of the program that owns it (an HWND can be reused)."""
    pid, ptime = c.be.process_ident(wid)
    return {"kind": "window", "id": wid, "pid": pid, "ptime": ptime}


def target_key(t):
    t = t or {"kind": "screen"}
    return {k: v for k, v in t.items() if k != "title"}


def resolve_target(c):
    t = c.st.get("target") or {"kind": "screen"}
    if t["kind"] == "screen":
        return {"kind": "screen", "x": c.sx, "y": c.sy, "w": c.sw, "h": c.sh}
    if t["kind"] == "monitor":
        for m in c.be.monitors():
            if m["name"] == t["name"]:
                return {"kind": "monitor", **m}
        raise Fail(f"monitor {t['name']} is gone; run `select` again")
    if t["kind"] == "region":
        return dict(t)
    if t["kind"] == "window":
        if not c.be.exists(t["id"]):
            raise Fail(f"window 0x{t['id']:x} ({t.get('title', '')}) no longer exists; run `select` again")
        if t.get("pid") is not None and tuple(c.be.process_ident(t["id"])) != (t["pid"], t.get("ptime")):
            raise Fail(f"window 0x{t['id']:x} now belongs to another program (the one you selected was closed); "
                       "run `select` again")
        return {"kind": "window", "id": t["id"], **c.be.describe(t["id"])}
    raise Fail(f"bad target in state: {t}")


def target_name(tgt):
    if tgt["kind"] == "window":
        return T(f"window \"{tgt['title']}\" ({tgt['class']})", f"окно «{tgt['title']}» ({tgt['class']})")
    if tgt["kind"] == "monitor":
        return T(f"monitor {tgt['name']} ({tgt['w']}×{tgt['h']})", f"монитор {tgt['name']} ({tgt['w']}×{tgt['h']})")
    if tgt["kind"] == "region":
        return T(f"screen area {tgt['w']}×{tgt['h']} @{tgt['x']},{tgt['y']}",
                 f"область экрана {tgt['w']}×{tgt['h']} @{tgt['x']},{tgt['y']}")
    return T(f"the whole screen ({tgt['w']}×{tgt['h']})", f"весь экран ({tgt['w']}×{tgt['h']})")


def target_rect_of(c, t):
    if not t:
        return None
    try:
        r = resolve_target(probe_ctx(c, t))
    except Fail:
        return None
    return {k: r[k] for k in ("x", "y", "w", "h")}


def grant_covers(c, grant, t):
    """Does the permission the user gave include target t?"""
    t = target_key(t)
    scope = grant.get("scope") or grant.get("target") or {}
    if t in (scope, grant.get("target")):
        return True
    if scope.get("kind") == "screen":
        return True
    if scope.get("kind") == "monitor":
        r, m = target_rect_of(c, t), target_rect_of(c, scope)
        return bool(r and m and m["x"] <= r["x"] + r["w"] // 2 < m["x"] + m["w"]
                    and m["y"] <= r["y"] + r["h"] // 2 < m["y"] + m["h"])
    return False


def scale_for(tgt, max_side):
    return min(1.0, max_side / max(tgt["w"], tgt["h"]))


def current_scale(c, tgt):
    return scale_for(tgt, c.st.get("max_side", DEFAULT_MAX_SIDE))


def image_size(c, tgt):
    s = current_scale(c, tgt)
    return tgt["w"] * s, tgt["h"] * s


def clamp_rect(c, tgt, x, y, w, h):
    """A rectangle in shot coordinates cut to the target image; Fail if nothing of it is inside."""
    iw, ih = image_size(c, tgt)
    x0, y0 = max(0.0, x), max(0.0, y)
    x1, y1 = min(iw, x + w), min(ih, y + h)
    if x1 - x0 < 1 or y1 - y0 < 1:
        raise Fail(f"area {x:g},{y:g} {w:g}x{h:g} is outside the target ({iw:.0f}x{ih:.0f})")
    return x0, y0, x1 - x0, y1 - y0


# ---------------------------------------------------------------- what is under a point / in front

def own_pids():
    """Processes of ai-screen itself: the agent must never click its own app, dialog or frame."""
    pids = {os.getpid()}
    for path in (OVERLAY_STATUS, APP_ALIVE):
        try:
            with open(path, encoding="utf-8") as f:
                pid = json.load(f).get("pid")
            if pid:
                pids.add(int(pid))
        except (OSError, ValueError, AttributeError):
            pass
    try:
        for name in os.listdir(ASKING_DIR):
            if name.isdigit():
                pids.add(int(name))
    except OSError:
        pass
    return pids


def asking_now():
    """Is a permission request on the screen right now (from any screenctl process)?"""
    now = time.time()
    try:
        names = os.listdir(ASKING_DIR)
    except OSError:
        return False
    for name in names:
        try:
            with open(os.path.join(ASKING_DIR, name), encoding="utf-8") as f:
                if float(f.read().strip() or 0) > now:
                    return True
        except (OSError, ValueError):
            pass
    return False


def _is_own(c, info):
    if not info:
        return False
    if info.get("pid") in own_pids():
        return True
    # fallback when a pid file is missing: the exact title of our app/dialog AND a Python process —
    # a web page called "ai-screen test" in a browser is not ours
    title = (info.get("title") or "").strip()
    proc = (info.get("class") or "").lower()
    ours = not proc or proc.startswith("python") or proc in ("ai-screen", "screenctl.py")
    return ours and title in APP_TITLES


def check_point_owner(c, rx, ry):
    """Input at screen point rx,ry goes only to the target (or its own popups and dialogs)."""
    if asking_now():
        raise Denied("a permission request is open on the screen; wait for the user's answer, do not click it")
    info = c.be.window_at(rx, ry)
    if _is_own(c, info):
        raise Fail("the ai-screen app or a permission dialog is under that point; the agent may not click it")
    t = c.st.get("target") or {"kind": "screen"}
    if t["kind"] != "window":
        return info
    if info is None or not c.be.belongs_to(info, t["id"]):
        who = f"«{info.get('title') or '?'}» ({info.get('class') or '?'})" if info else "nothing"
        raise Fail(f"another window covers that point: {who}. Close the popup or take a new shot; "
                   "input goes only into the selected window")
    return info


def foreground_ok(c, tgt):
    if tgt["kind"] != "window":
        info = c.be.foreground_info()
        if not info or _is_own(c, info):
            return False
        d = c.be.describe(info["hwnd"])  # keys go to the front window: it must lie inside the target
        cx, cy = d["x"] + d["w"] // 2, d["y"] + d["h"] // 2
        return tgt["x"] <= cx < tgt["x"] + tgt["w"] and tgt["y"] <= cy < tgt["y"] + tgt["h"]
    info = c.be.foreground_info()
    return bool(info) and c.be.belongs_to(info, tgt["id"])


def ensure_visible(c, tgt, args):
    """Raise the target window (or accept its own dialog in front); Fail if it cannot be brought up."""
    if tgt["kind"] != "window" or getattr(args, "no_activate", False):
        return tgt
    if foreground_ok(c, tgt) and "hidden" not in tgt.get("state", []):
        return tgt
    c.be.activate(tgt["id"])
    tgt = {"kind": "window", "id": tgt["id"], **c.be.describe(tgt["id"])}
    if not foreground_ok(c, tgt):
        fg = c.be.foreground_info() or {}
        raise Fail(f"could not bring the target to the front (in front: «{fg.get('title', '?')}»). "
                   "Ask the user to click the window once, or run `activate`")
    return tgt


def ensure_focus(c):
    """Keys go to the foreground window: it must be the target (or its own dialog)."""
    if asking_now():
        raise Denied("a permission request is open on the screen; wait for the user's answer")
    tgt = resolve_target(c)
    if not foreground_ok(c, tgt):
        fg = c.be.foreground_info() or {}
        raise Fail(f"the target lost the keyboard focus (in front: «{fg.get('title', '?')}»); stopped typing. "
                   "Click into the field again")


def to_root(c, xx, yy):
    """Shot pixels -> screen pixels; points outside the target only on the target's own popup."""
    tgt = resolve_target(c)
    last = c.st.get("last_shot")
    if not last:
        raise Fail("no screenshot of this target yet; run `shot` first so coordinates mean something")
    s = current_scale(c, tgt)
    if (tgt["w"], tgt["h"]) != (last["target_w"], last["target_h"]):
        print("warning: target was resized since the last shot; take a new shot", file=sys.stderr)
    w_img, h_img = tgt["w"] * s, tgt["h"] * s
    rx, ry = tgt["x"] + round(xx / s), tgt["y"] + round(yy / s)
    if not (c.sx <= rx < c.sx + c.sw and c.sy <= ry < c.sy + c.sh):
        raise Fail(f"point {xx:g},{yy:g} maps to {rx},{ry}, off-screen")
    if not (0 <= xx < w_img and 0 <= yy < h_img):
        t = c.st.get("target") or {}
        info = c.be.window_at(rx, ry) if t.get("kind") == "window" else None
        if not (info and c.be.belongs_to(info, t["id"])):
            raise Fail(f"point {xx:g},{yy:g} is outside the target ({w_img:.0f}x{h_img:.0f})")
    return tgt, rx, ry


# ---------------------------------------------------------------- stop checks

def check_paused():
    # re-read from disk: the panel or the hotkey can stop the agent while a batch is running
    if is_paused():
        info = pause_info() or {}
        raise Denied(f"PAUSED: the user stopped the agent {pause_reason(info)}. Do not continue; tell the user "
                     "how and when it was stopped and ask what to do (if they say continue: `screenctl resume`).")


def failsafe(c):
    check_paused()
    px, py = c.be.pointer()
    if list(c.st.get("agent_pointer") or []) == [px, py]:
        return  # the agent's own last move ended there, not the user's
    for m in c.be.monitors():
        if abs(px - m["x"]) <= FAILSAFE_PX and abs(py - m["y"]) <= FAILSAFE_PX:
            raise Denied("FAILSAFE: pointer is in a monitor's top-left corner — the user asked to stop. "
                         "Do not continue; ask the user what to do.")


def make_check(c, focus_every=0):
    """Callback for long input loops: stop at once on a pause; re-check focus every N steps."""
    def check(i):
        check_paused()
        if focus_every and i and i % focus_every == 0:
            ensure_focus(c)
    return check


# ---------------------------------------------------------------- the pointer

def glide(c, x, y, duration=None):
    """Move the real pointer the way a person would: eased, slightly curved, visible."""
    import math
    sx, sy = c.be.pointer()
    dist = math.hypot(x - sx, y - sy)
    if duration is None:
        duration = min(0.45, max(0.12, dist / 2800)) if c.cfg.get("mouse_glide", True) else 0
    elif not 0 <= duration <= MAX_GLIDE_S:  # the agent must not hold the user's mouse for long
        raise Fail(f"--duration must be 0..{MAX_GLIDE_S:g} seconds")
    duration /= c.cfg.get("mouse_speed", 1.0)  # the user's slider
    c.st["agent_pointer"] = [x, y]
    if duration <= 0.01 or dist < 3:
        c.be.move(x, y)
        return
    # a quadratic curve: the control point is pushed sideways a little, like a wrist arc
    bend = random.choice((-1, 1)) * min(60, dist * 0.08)
    mx, my = (sx + x) / 2, (sy + y) / 2
    nx, ny = -(y - sy) / dist, (x - sx) / dist
    cx, cy = mx + nx * bend, my + ny * bend
    steps = max(8, int(duration * 90))
    for i in range(1, steps + 1):
        if i % 8 == 0:
            check_paused()  # the stop hotkey works mid-glide too
        t = i / steps
        e = 4 * t ** 3 if t < .5 else 1 - (-2 * t + 2) ** 3 / 2  # ease in-out
        px = (1 - e) ** 2 * sx + 2 * (1 - e) * e * cx + e ** 2 * x
        py = (1 - e) ** 2 * sy + 2 * (1 - e) * e * cy + e ** 2 * y
        c.be.move(round(px), round(py))
        time.sleep(duration / steps)
    c.be.move(x, y)


# ---------------------------------------------------------------- the frame + stop hotkey process

def overlay_status():
    try:
        with open(OVERLAY_STATUS, encoding="utf-8") as f:
            st = json.load(f)
        return st if time.time() - st.get("time", 0) < 4 else None
    except (OSError, ValueError, AttributeError):
        return None


def ensure_overlay(cfg):
    """Start the frame/hotkey process if it is not running yet."""
    import subprocess
    import sc_overlay
    if sc_overlay.is_running(sys.modules[__name__]):
        return
    cmd = [sys.executable, os.path.join(HERE, "screenctl.py"), "_overlay"]
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": HERE}
    if IS_WIN:
        exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")  # no console window
        if os.path.exists(exe):
            cmd[0] = exe
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)


def require_stop_hotkey(cfg, wait_s=8.0):  # a cold start loads tkinter + Pillow: give it time
    """The user must be able to stop the agent: the overlay runs and holds the hotkey."""
    ensure_overlay(cfg)
    deadline = time.time() + wait_s
    while True:
        st = overlay_status()
        if st and st.get("hotkey_ok"):
            return
        if st and st.get("hotkey_ok") is False:
            raise Denied(f"the stop hotkey {cfg.get('stop_hotkey')} is taken by another program, so the user "
                         "could not stop the agent. Ask the user to free it or pick another one "
                         "(stop_hotkey in config.json); do not continue")
        if time.time() > deadline:
            raise Denied("the ai-screen frame with the stop hotkey did not start (see `screenctl doctor` and the "
                         "log), so the user could not stop the agent; do not continue")
        time.sleep(0.05)


def touch_active(c, require_stop=True):
    """The agent is working: keep the frame up for overlay_idle_minutes more."""
    c.st["active_until"] = time.time() + 60 * c.cfg["overlay_idle_minutes"]
    g = c.st.get("grant")
    if c.cfg["confirm"] == "window" and g and grant_covers(c, g, c.st.get("target")):
        g["until"] = c.st["active_until"]  # the permission lasts as long as the agent keeps working
    c.save()
    if require_stop:
        require_stop_hotkey(c.cfg)
        return
    try:
        ensure_overlay(c.cfg)
    except Exception as e:  # the panel showing the frame is a courtesy
        print(f"warning: overlay did not start: {e}", file=sys.stderr)


# ---------------------------------------------------------------- key names

KEY_ALIASES = {
    "ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L", "shift": "Shift_L",
    "super": "Super_L", "win": "Super_L", "meta": "Super_L", "cmd": "Super_L",
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape",
    "tab": "Tab", "space": "space", "backspace": "BackSpace", "bs": "BackSpace",
    "del": "Delete", "delete": "Delete", "ins": "Insert", "insert": "Insert",
    "home": "Home", "end": "End", "pgup": "Prior", "pageup": "Prior",
    "pgdn": "Next", "pagedown": "Next", "up": "Up", "down": "Down",
    "left": "Left", "right": "Right", "menu": "Menu", "print": "Print",
    "minus": "minus", "plus": "plus", "equal": "equal", "comma": "comma",
    "period": "period", "dot": "period", "slash": "slash", "backslash": "backslash",
}


def split_combo(combo):
    parts, cur = [], ""
    for ch in combo:
        if ch == "+" and cur:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur:
        parts.append(cur)
    out = []
    for p in parts:
        p = p.strip()
        alias = KEY_ALIASES.get(p.lower())
        if alias:
            out.append(alias)
        elif len(p) == 1:
            out.append(p.lower() if p.isascii() and p.isalpha() else p)
        else:
            out.append(p)
    if not out:
        raise Fail(f"empty key combo: {combo!r}")
    return out


def check_combo_allowed(names):
    low = {n.lower() for n in names}
    # right-hand modifiers count as the left ones: ctrl_r+alt_r+backspace is the same combo
    low = {n.replace("_r", "_l") if n in ("control_r", "alt_r", "shift_r") else n for n in low}
    bad_key = next((n for n in low if n.startswith(DENIED_KEY_PREFIXES)), None)
    if bad_key and bad_key.startswith(("super", "win", "hyper")):
        raise Fail("the Win key is not allowed: it opens the system shell outside the target")
    if bad_key:
        raise Fail(f"{bad_key} is a system key (power, sleep, log off, launch …): not allowed")
    for bad in DENIED_COMBOS:
        if bad <= low:
            raise Fail(f"{'+'.join(sorted(low))} is not allowed: it leaves or closes the target, "
                       "or reaches the system")
