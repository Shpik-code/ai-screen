#!/usr/bin/env python3
"""screenctl — let an AI agent see and drive a chosen window, monitor or the whole screen.

Linux (X11) and Windows. The person at this machine allows access once per window
(or monitor / screen) in the ai-screen app or a native "Allow / Deny" dialog; nothing
happens without that answer and there is no switch to turn it off. The stop hotkey
(default Ctrl+Alt+Q) or the app's stop button ends it at once.

Coordinates given to input commands are always pixels of the last `shot` image of
the current target (top-left of the target = 0,0); the tool converts them to
screen pixels itself (monitor offsets, downscaling, Windows DPI).

Exit codes: 0 ok · 2 error (read the message) · 3 denied / paused / failsafe (stop, ask the user)
· 4 a find/wait/expect condition is not met (re-plan from the printed state).
"""

import os
import shlex
import sys
import time

if sys.version_info < (3, 8):
    sys.exit("screenctl needs Python 3.8+")

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1251/cp866
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.platform.startswith("linux"):  # Pillow / python-xlib: fetched without root on a bare machine
    import sc_deps  # noqa: E402
    sc_deps.ensure()

# the names below are the module's public face: sc_ui, sc_app and sc_overlay use them as `core.X`
from sc_common import Denied, Fail  # noqa: E402,F401
from sc_core import *  # noqa: E402,F401,F403
from sc_core import (DEFAULT_MAX_SIDE, Ctx, Plan, check_paused, ensure_visible, failsafe,  # noqa: E402,F401
                     get_backend, glide, is_paused, load_config, load_state, log, overlay_status,
                     resolve_target, scale_for, to_root, check_point_owner, touch_active)
from sc_gate import (ANSWER_FILE, APP_ALIVE, REQUEST_FILE, app_alive, finish_grant, gate,  # noqa: E402,F401
                     hotkey_text)
from sc_actions import (FRAMED, PLANNERS, after_action, plan_resume, plan_ui, set_target)  # noqa: E402,F401
from sc_text import NotMet  # noqa: E402
import sc_core as _core  # noqa: E402


def grab(c, rect):  # lazy: Pillow is loaded only by commands that make images
    import sc_images
    return sc_images.grab(c, rect)


def decode_input(data):
    """Bytes from a pipe -> text. UTF-8 first (bash, Git Bash, MCP, Python), UTF-16 with a BOM
    (some PowerShell setups), else the console's code page. Windows' default stdin decoding (cp1251)
    would garble UTF-8 Cyrillic."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        import locale
        return data.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


def read_stdin():
    stream = getattr(sys.stdin, "buffer", None)
    return decode_input(stream.read()) if stream is not None else sys.stdin.read()


def prepare_args(args):
    if args.cmd == "type":
        args.text_value = read_stdin() if args.text == "-" else args.text
    return args


MAX_BATCH_STEPS = 50


def parse_batch(text, parser):
    """Steps of a batch: one command per line, POSIX shell quoting, # comments."""
    out = []
    for ln in (x.strip() for x in text.splitlines()):
        if not ln or ln.startswith("#"):
            continue
        if len(out) >= MAX_BATCH_STEPS:
            raise Fail(f"batch: at most {MAX_BATCH_STEPS} steps")
        try:
            sub = parser.parse_args(shlex.split(ln, posix=True))
        except (SystemExit, ValueError):
            raise Fail(f"batch: cannot parse step: {ln}")
        if sub.cmd not in PLANNERS or sub.cmd == "select":
            raise Fail(f"batch: `{sub.cmd}` is not allowed in a batch")
        if sub.cmd == "type" and sub.text == "-":
            raise Fail("batch: `type -` cannot read stdin inside a batch")
        need = {"click": ("x", "y"), "move": ("x", "y"), "highlight": ("x", "y"),
                "mark": ("x1", "y1", "x2", "y2")}.get(sub.cmd)
        if need and not getattr(sub, "text_q", None) and any(getattr(sub, n) is None for n in need):
            raise Fail(f"batch: `{sub.cmd}` needs {' '.join(n.upper() for n in need)} or --text 'label': {ln}")
        if sub.cmd == "reveal" and not sub.text_q:
            raise Fail(f"batch: `reveal` needs --text 'label': {ln}")
        out.append(sub)
    if not out:
        raise Fail("batch: no steps on stdin")
    return out


# A shot right after typing/clicking caught the page before it redrew: the agent then "fixed" text that
# was already right. Inside a batch, a look that follows an action waits for the screen to settle first.
BATCH_ACTIONS = {"click", "move", "drag", "scroll", "type", "key", "mark", "activate", "goto", "reveal"}
BATCH_LOOKS = {"shot", "zoom"}
BATCH_SETTLE_MS = 1500


def plan_for(c, cmd, args):
    """A step's plan: through the browser extension in background mode, else with the mouse and keyboard."""
    import sc_bg
    plan = sc_bg.planner_for(c, cmd, args)
    if plan is not None:
        plan.bg = True
        return plan
    return PLANNERS[cmd](c, args)


def cmd_batch(c, args, parser):
    steps = parse_batch(read_stdin(), parser)
    plans = [plan_for(c, s.cmd, prepare_args(s)) for s in steps]
    gate(c, plans)
    try:
        touch_active(c)
        dirty = False
        for i, (s, p) in enumerate(zip(steps, plans), 1):
            try:
                if dirty and s.cmd in BATCH_LOOKS and not getattr(p, "bg", False):
                    import sc_images
                    waited, settled = sc_images.wait_stable(c, resolve_target(c), BATCH_SETTLE_MS)
                    print(f"waited {waited} ms for the screen to settle" + ("" if settled else " (still changing)"))
                dirty = s.cmd in BATCH_ACTIONS or (dirty and s.cmd not in BATCH_LOOKS)
                p.run()
            except Fail as e:
                raise type(e)(f"batch stopped at step {i}/{len(plans)} ({p.label}): {e}")
    finally:
        c.save()  # also after a failed step: the agent's pointer position and coordinates stay known
        finish_grant(c)


# ---------------------------------------------------------------- ungated commands

def cmd_target(c, args):
    raw = c.st.get("target")
    if is_paused(c.st):
        print(f"PAUSED by the user {_core.pause_reason(_core.pause_info(c.st))}; `screenctl resume` asks to lift it")
    if not raw:
        print("no target selected (defaults to the whole screen)")
        return
    try:
        import json
        print(json.dumps(resolve_target(c), ensure_ascii=False, indent=1))
    except Fail as e:
        print(f"saved target: {raw}\nnot usable: {e}")


def cmd_pointer(c, args):
    px, py = c.be.pointer()
    try:
        tgt = resolve_target(c)
    except Fail as e:
        print(f"screen {px},{py}; target not usable: {e}")
        return
    s = scale_for(tgt, c.st.get("max_side", DEFAULT_MAX_SIDE))
    print(f"screen {px},{py}; shot coordinates {(px - tgt['x']) * s:.0f},{(py - tgt['y']) * s:.0f}")


def cmd_done(c, args):
    import sc_bg
    import sc_images
    sc_bg.detach_all()  # the browser's "debugging" bar goes away with it
    c.st["active_until"] = 0
    hl = c.st.get("highlight")
    if hl and hl.get("until", 0) < time.time():
        c.st.pop("highlight", None)  # a highlight still on screen stays until its time is up
    c.st.pop("grant", None)  # finished: the next task asks for the window again
    c.st.pop("grant_pending", None)
    c.st.pop("last_shot", None)
    c.st.pop("thumb", None)
    try:
        resolve_target(c)
    except Fail:
        c.st.pop("target", None)  # the window is gone: do not leave a dead target for the next task
    c.save()
    sc_images.clear_shots()
    log("done: the agent released the target")
    print("done: frame removed, access closed, screenshots deleted")


def cmd_doctor(args):
    import importlib.util
    print(f"screenctl {_core.VERSION}  python {sys.version.split()[0]}  platform {sys.platform}")
    if _core.wayland_note():
        print("WARNING: " + _core.wayland_note())
    print(f"config: {_core.CONFIG_FILE}" + (f" + your settings {_core.SETTINGS_FILE}"
                                            if _core.SETTINGS_FILE != _core.CONFIG_FILE else ""))
    cfg = load_config()
    print(f"confirm: {cfg['confirm']}  session_minutes: {cfg['session_minutes']}  "
          f"dialog_timeout_s: {cfg['dialog_timeout_s']}  stop_hotkey: {cfg['stop_hotkey']}")
    import sc_i18n
    print(f"language of dialogs and the app: {sc_i18n.current()} (setting: {cfg['language']})")
    print(f"state: {_core.STATE_DIR}")
    for mod, proj in (("PIL", "pillow"), ("Xlib", "python-xlib")) if not _core.IS_WIN else (("PIL", "pillow"),):
        spec = importlib.util.find_spec(mod)
        where = " (fetched into pydeps)" if spec and "pydeps" in (spec.origin or "") else ""
        print(f"{proj}: {'ok' + where if spec else 'MISSING — pip install --user ' + proj}")
    import sc_confirm
    print(f"dialog: {sc_confirm.available() or 'NONE — every action will be refused'}")
    import sc_ocr
    import sc_perceive
    import sc_setup
    a11y = "UI Automation" if _core.IS_WIN else "AT-SPI"
    print(f"text reading: {a11y} {'ok' if sc_perceive.backend() else 'MISSING'}, OCR "
          + (sc_ocr.available() or "missing (fetched on first need, or now with `screenctl setup`)"))
    need = sc_setup.missing()
    if need:
        print("browser page text: OFF for " + " and ".join({"desktop": "Firefox", "chromium": "Chrome/Yandex"}[n]
                                                          for n in need)
              + " — image-only (slow); `screenctl setup` asks the user to switch it on")
    import sc_app
    kind = ("pywebview" if _core.IS_WIN else "GTK + WebKit") if sc_app.available() else \
        "NOT AVAILABLE — requests use the plain dialog"
    print(f"app window: {kind}" + (" (running)" if app_alive() else ""))
    st = load_state()
    if is_paused(st):
        print(f"paused: YES — the user stopped the agent {_core.pause_reason(_core.pause_info(st))}; "
              "`resume` asks to lift it")
    else:
        print("paused: no")
    hours = cfg.get("pause_expire_hours", 0)
    print(f"a stop lifts itself: {f'after {hours} h' if hours else 'never (pause_expire_hours: 0)'}")
    g = st.get("grant") or {}
    left = int(g.get("until", 0) - time.time())
    print(f"grant: {(g.get('scope') or {}).get('kind', '?')}, {left}s left" if left > 0 else "grant: none")
    ov = overlay_status()
    print("overlay: " + ("not running (starts with the next action)" if not ov else
                         f"running, stop hotkey {'OK' if ov.get('hotkey_ok') else 'NOT REGISTERED'}"))
    try:
        be = get_backend()
        print(f"backend: {be.name}")
        x, y, w, h = be.screen_rect()
        print(f"screen: {w}x{h} @{x},{y}")
        for m in be.monitors():
            print(f"  monitor {m['index']}: {m['name']} {m['w']}x{m['h']} @{m['x']},{m['y']}"
                  + ("  primary" if m["primary"] else ""))
        if st.get("target"):
            try:
                resolve_target(Ctx(be, st, cfg))
                print(f"target: {st['target'].get('kind')} ok")
            except Fail as e:
                print(f"target: stale — {e}")
        print("ok")
    except Fail as e:
        print(f"backend: FAILED — {e}")
        sys.exit(2)


# ---------------------------------------------------------------- CLI

def build_parser():
    import argparse
    p = argparse.ArgumentParser(prog="screenctl", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=_core.VERSION)

    def glide_s(v):  # the agent must not hold the user's mouse for long
        f = float(v)
        if not 0 <= f <= _core.MAX_GLIDE_S:
            raise argparse.ArgumentTypeError(f"must be 0..{_core.MAX_GLIDE_S:g} seconds")
        return f
    sub = p.add_subparsers(dest="cmd", required=True)

    def action_opts(sp, activate=True):
        sp.add_argument("--shot", action="store_true",
                        help="new screenshot afterwards, once the screen has settled")
        sp.add_argument("--wait", type=int, default=0, metavar="MS",
                        help="with --shot: longest wait for the screen to settle (default 2500); "
                             "without: a plain pause")
        sp.add_argument("--grid", action="store_true", help="grid on the --shot image")
        if activate:
            sp.add_argument("--no-activate", action="store_true", help="do not raise the target window first")

    sub.add_parser("doctor", help="check dependencies, backend, pause/grant/overlay state (no confirmation)")
    sp = sub.add_parser("setup", help="make windows readable as text: fetch OCR, ask the user to switch on "
                                      "browser page text (Firefox/Chrome/Yandex)")
    sp.add_argument("--off", action="store_true", help="switch browser page text off again")
    sp = sub.add_parser("windows", help="list windows and monitors")
    sp.add_argument("filter", nargs="?", help="regex on title/process")
    sp.add_argument("--all", action="store_true", help="include panels and other skip-taskbar windows")

    sp = sub.add_parser("select", help="choose what the agent controls")
    sp.add_argument("what", choices=["pick", "window", "monitor", "screen", "region"])
    sp.add_argument("arg", nargs="?", help="window 0xID or title/process regex, monitor name/index, or X,Y,W,H")
    sp.add_argument("--timeout", type=int, default=60, help="seconds to wait for the user's click (pick)")

    sub.add_parser("target", help="show the current target and pause state (no confirmation)")
    sub.add_parser("pointer", help="where the pointer is (no confirmation)")

    sp = sub.add_parser("shot", help="screenshot of the target (JPEG; --png for crisp small text)")
    sp.add_argument("--grid", action="store_true", help="overlay a labelled coordinate grid")
    sp.add_argument("--grid-step", type=int, default=100)
    sp.add_argument("--max", type=int, help=f"longest side in px (default {DEFAULT_MAX_SIDE}; sticky)")
    sp.add_argument("--no-cursor", action="store_true", help="do not mark the pointer")
    sp.add_argument("--png", action="store_true", help="lossless PNG instead of JPEG")
    sp.add_argument("--region", type=float, nargs=4, metavar=("X", "Y", "W", "H"),
                    help="only this part (shot coordinates), at native resolution")
    sp.add_argument("--if-changed", action="store_true",
                    help="print `unchanged` and no image if nothing changed; else only the changed part")

    sp = sub.add_parser("zoom", help="magnified crop of part of the target, gridded in shot coordinates")
    for a in ("x", "y", "w", "h"):
        sp.add_argument(a, type=float)
    sp.add_argument("--max", type=int, default=1200)
    sp.add_argument("--grid-step", type=float, default=10, help="grid step in shot px")
    sp.add_argument("--no-grid", action="store_true")
    sp.add_argument("--png", action="store_true")

    def text_opts(sp):
        sp.add_argument("--text", dest="text_q", metavar="LABEL",
                        help="find the element by its text when the step runs, instead of X Y")
        sp.add_argument("--role", help="with --text: button, link, edit, menuitem, tabitem, checkbox, listitem …")
        sp.add_argument("--nth", type=int, help="with --text: the N-th of equally good matches (reading order)")

    def cond_opts(sp, default_timeout):
        g = sp.add_mutually_exclusive_group(required=True)
        g.add_argument("--text", help="until this text/control is on screen")
        g.add_argument("--gone", metavar="TEXT", help="until this text/control has disappeared")
        g.add_argument("--title", metavar="REGEX", help="until the window title matches")
        g.add_argument("--value", nargs=2, metavar=("FIELD", "TEXT"), help="until the field contains TEXT")
        g.add_argument("--focused", metavar="ROLE_OR_NAME", help="until the keyboard focus is on such an element")
        g.add_argument("--stable", action="store_true", help="until the screen stops changing")
        sp.add_argument("--role", help="limit --text/--gone/--value to one kind of control")
        sp.add_argument("--timeout", type=float, default=None, help=f"seconds (default {default_timeout:g})")

    sp = sub.add_parser("see", help="the target's controls and text as lines with shot coordinates (no image)")
    sp.add_argument("--filter", metavar="REGEX", help="only elements whose text matches")
    sp.add_argument("--role", help="only this kind of control (button, link, edit, …)")
    sp.add_argument("--limit", type=int, default=150)
    sp.add_argument("--all", action="store_true", help="also elements scrolled out of view")
    sp.add_argument("--offset", type=int, default=0, help="skip the first N lines (the next page of a long list)")
    sp.add_argument("--full", action="store_true", help="names and values uncut (a link's whole address)")
    sp.add_argument("--ocr", action="store_true", help="read the text by OCR even if controls are available")
    sp.add_argument("--no-activate", action="store_true")

    sp = sub.add_parser("find", help="where a text/control is (shot coordinates); exit 4 if not there")
    sp.add_argument("query")
    sp.add_argument("--role")
    sp.add_argument("--limit", type=int, default=10)
    sp.add_argument("--full", action="store_true", help="names and values uncut (a link's whole address)")
    sp.add_argument("--no-activate", action="store_true")

    sp = sub.add_parser("wait", help="wait for a condition (default 10 s); exit 4 if it is not met")
    cond_opts(sp, 10)
    sp.add_argument("--no-activate", action="store_true")
    sp = sub.add_parser("expect", help="check a condition (waits up to 2 s); in a batch it stops the chain (exit 4)")
    cond_opts(sp, 2)
    sp.add_argument("--no-activate", action="store_true")

    sp = sub.add_parser("click", help="click at shot coordinates, or on an element: click --text 'Sign in'")
    sp.add_argument("x", type=float, nargs="?")
    sp.add_argument("y", type=float, nargs="?")
    sp.add_argument("--button", choices=("left", "middle", "right"), default="left")
    sp.add_argument("--count", type=int, default=1, help="2 = double click, 3 = triple (max 3)")
    sp.add_argument("--duration", type=glide_s, default=None, help="seconds to glide there, 0..2 (default: by distance)")
    text_opts(sp)
    action_opts(sp)

    sp = sub.add_parser("move", help="move the pointer (hover), to X Y or --text 'label'")
    sp.add_argument("x", type=float, nargs="?")
    sp.add_argument("y", type=float, nargs="?")
    sp.add_argument("--duration", type=glide_s, default=None, help="seconds to glide there, 0..2 (default: by distance)")
    text_opts(sp)
    action_opts(sp)

    sp = sub.add_parser("drag", help="press at x1,y1, drag to x2,y2, release")
    for a in ("x1", "y1", "x2", "y2"):
        sp.add_argument(a, type=float)
    sp.add_argument("--button", choices=("left", "middle", "right"), default="left")
    sp.add_argument("--duration", type=glide_s, default=0.45, help="0..2 seconds")
    action_opts(sp)

    sp = sub.add_parser("scroll", help="mouse wheel over the target (or --at a point inside it)")
    sp.add_argument("direction", choices=["up", "down", "left", "right"])
    sp.add_argument("amount", type=int, nargs="?", default=3, help="wheel clicks (max 30)")
    sp.add_argument("--at", type=float, nargs=2, metavar=("X", "Y"), help="move the pointer here first")
    action_opts(sp)

    sp = sub.add_parser("type", help="type text into the focused field (any Unicode). '-' reads stdin; "
                                     "text starting with '-': type -- '-text'")
    sp.add_argument("text")
    sp.add_argument("--into", metavar="FIELD", help="first click the field with this label/placeholder")
    sp.add_argument("--clear", action="store_true", help="with --into: select all in the field first (replace)")
    sp.add_argument("--enter", action="store_true", help="press Enter after the text")
    sp.add_argument("--newline", choices=("enter", "shift-enter"), default="enter",
                    help="how line breaks in the text are typed (shift-enter: new line in chats without sending)")
    sp.add_argument("--delay", type=int, default=None, metavar="MS",
                    help="pause between characters (default: from the typing-speed slider, 15 ms at x1)")
    sp.add_argument("--paste", action="store_true",
                    help="put the text in with Ctrl+V through the clipboard (fields with an input mask: prices, "
                         "phones); with --into this happens by itself when the typed text did not stick")
    action_opts(sp, activate=False)

    sp = sub.add_parser("key", help="keys / combos: Tab Escape Return ctrl+a shift+Tab F5 (no Win, Alt+Tab, Alt+F4)")
    sp.add_argument("combos", nargs="+")
    sp.add_argument("--repeat", type=int, default=1, help="max 20")
    action_opts(sp, activate=False)

    sub.add_parser("activate", help="raise and focus the target window")
    sub.add_parser("batch", help="several steps from stdin (one command per line), ONE confirmation")

    sp = sub.add_parser("ui", help="open the ai-screen app: pick the target, stop the agent, see the log")

    sp = sub.add_parser("highlight", help="show the user a place: box X Y W H, ring at X Y, or --text 'label'")
    sp.add_argument("x", type=float, nargs="?")
    sp.add_argument("y", type=float, nargs="?")
    sp.add_argument("w", type=float, nargs="?")
    sp.add_argument("h", type=float, nargs="?")
    text_opts(sp)
    sp.add_argument("--say", help="caption next to it, e.g. what was found")
    sp.add_argument("--seconds", type=float, default=8, help="how long it stays (default 8, max 60)")
    sp.add_argument("--point", action="store_true", help="also glide the mouse pointer there")
    action_opts(sp)

    sp = sub.add_parser("mark", help="select text with the mouse: X1 Y1 X2 Y2, or the element --text 'words'")
    for a in ("x1", "y1", "x2", "y2"):
        sp.add_argument(a, type=float, nargs="?")
    text_opts(sp)
    action_opts(sp)

    sp = sub.add_parser("url", help="the address of the page in the target browser window")
    sp.add_argument("--no-activate", action="store_true")
    sp = sub.add_parser("page", help="all text/links/buttons of the page, also scrolled-away parts, with positions")
    sp.add_argument("--grep", metavar="REGEX", help="only lines matching")
    sp.add_argument("--limit", type=int, default=400)
    sp.add_argument("--offset", type=int, default=0, help="skip the first N lines (the next page)")
    sp.add_argument("--full", action="store_true", help="texts uncut, links with their whole address")
    sp.add_argument("--no-activate", action="store_true")
    sp = sub.add_parser("goto", help="open an http(s) address in the target browser: Ctrl+L, address, Enter")
    sp.add_argument("url")
    sp.add_argument("--timeout", type=float, default=20, help="seconds to wait for the page (default 20)")
    sp = sub.add_parser("reveal", help="scroll with the wheel until --text 'label' is in view")
    text_opts(sp)
    sp.add_argument("--no-activate", action="store_true")

    sub.add_parser("done", help="the agent has finished: frame off, access closed, shots deleted (no confirmation)")
    sub.add_parser("resume", help="lift the pause set by the stop hotkey or the panel (asks the user)")
    sub.add_parser("_overlay", help="internal: the on-screen frame process")
    sp = sub.add_parser("_app", help="internal: the app as started from the desktop menu")
    sp.add_argument("--agent", action="store_true", help="internal: started for an agent's request; closes itself when the agent is done")
    return p


def run_gated(c, args):
    plan = plan_for(c, args.cmd, prepare_args(args))
    if not getattr(plan, "bg", False):
        import sc_bg
        note = sc_bg.note_unavailable(c) if args.cmd in sc_bg.COMMANDS else None
        if note:
            print(f"note: {note}", file=sys.stderr)
    gate(c, [plan])
    try:
        if args.cmd in FRAMED and args.cmd != "select":
            touch_active(c)
        plan.run()
        if args.cmd == "select":
            touch_active(c)  # after the run, so the frame goes straight to the new target
        c.save()
    finally:
        finish_grant(c)  # an approved window stays approved even if the action itself failed


def main():
    _core.harden_state_dir()  # before anything is written: screenshots and the log are private
    parser = build_parser()
    args = parser.parse_args()
    if args.cmd == "doctor":
        return cmd_doctor(args)
    if args.cmd == "setup":  # changes nothing without the user's own yes in its dialog
        import sc_setup
        return sc_setup.run_setup(args.off)
    try:
        if args.cmd == "_overlay":
            import sc_overlay
            return sc_overlay.run(_core)
        c = Ctx(get_backend(), load_state(), load_config())
        if args.cmd == "target":
            return cmd_target(c, args)
        if args.cmd == "pointer":
            return cmd_pointer(c, args)
        if args.cmd == "batch":
            return cmd_batch(c, args, parser)
        if args.cmd == "_app":  # the menu launcher (the user's to close) or an agent's request (--agent)
            import sc_app
            return sc_app.run(_core, agent=args.agent)
        if args.cmd == "done":
            return cmd_done(c, args)
        if args.cmd in ("resume", "ui"):
            plan = (plan_resume if args.cmd == "resume" else plan_ui)(c, args)
            gate(c, [plan], allow_paused=True)  # the app is where a pause gets lifted
            return plan.run()
        run_gated(c, args)
    except Denied as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(3)
    except NotMet as e:  # a check did not hold: re-plan from the printed state, not a tool error
        print(f"not met: {e}", file=sys.stderr)
        sys.exit(4)
    except Fail as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        sys.exit(3)
    except Exception as e:  # keep the 0/2/3/4 contract: an agent must never see a bare traceback exit 1
        internal_error(e)


def internal_error(e):
    """Log the traceback (one line, like every log entry) and exit 2 with a short message."""
    import traceback
    try:
        log("internal error: " + traceback.format_exc())
    except Exception:
        pass
    print(f"error: internal error: {type(e).__name__}: {e} (details in the log: {_core.LOG_FILE})", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
