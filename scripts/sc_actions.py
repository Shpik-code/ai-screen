"""What each screenctl command does, as a Plan: a text for the user and a run() after approval."""

import json
import re
import sys
import time

import sc_core as core
from sc_common import Fail
from sc_core import Plan
from sc_i18n import T

BUTTONS = ("left", "middle", "right")
BUTTON_RU = {"left": "левой", "middle": "средней", "right": "правой"}
BUTTON_EN = {"left": "Left", "middle": "Middle", "right": "Right"}
PRESS_PAUSE = 0.05  # a beat on the target before pressing, so the user sees where
MAX_WAIT_MS = 30000
TAB_SWITCH_WAIT_S = 2.0  # for the window title to follow the switched tab


def after_action(c, args):
    """--shot: wait until the screen settles (up to --wait, default 2.5 s), then a new shot."""
    if getattr(args, "wait", 0) and not 0 <= args.wait <= MAX_WAIT_MS:
        raise Fail(f"--wait must be 0..{MAX_WAIT_MS} ms")
    if getattr(args, "shot", False):
        import argparse
        import sc_images
        tgt = core.resolve_target(c)
        waited, settled = sc_images.wait_stable(c, tgt, args.wait or 2500)
        print(f"waited {waited} ms for the screen to settle" + ("" if settled else " (still changing)"))
        sc_images.take_shot(c, argparse.Namespace(max=None, grid=getattr(args, "grid", False), grid_step=100,
                                                  no_cursor=False, no_activate=True, png=False, region=None,
                                                  if_changed=False))
    elif getattr(args, "wait", 0):
        time.sleep(args.wait / 1000)


def shot_suffix(args):
    return T(" Then a screenshot.", " Затем снимок экрана.") if getattr(args, "shot", False) else ""


def _limit(value, top, what):
    if not 1 <= value <= top:
        raise Fail(f"{what} must be 1..{top}")


def grant_scope_kind(c):
    g = c.st.get("grant") or {}
    return (g.get("scope") or g.get("target") or {}).get("kind")


def plan_windows(c, args):
    rx = core.safe_regex(args.filter) if args.filter else None

    def run():
        act = c.be.active()
        t = c.st.get("target") or {"kind": "screen"}
        # under a one-window permission the agent sees only that window and its own dialogs
        only = t["id"] if (c.approved_by == "grant" and grant_scope_kind(c) == "window"
                           and t["kind"] == "window") else None
        shown = 0
        for wid in c.be.clients():
            try:
                info = c.be.describe(wid)
            except Exception:
                continue
            if only is not None and wid != only and not c.be.belongs_to(c.be.window_info(wid), only):
                continue
            if "skip_taskbar" in info["state"] and not args.all:
                continue
            if rx and not rx.search(info["title"] + " " + info["class"]):
                continue
            shown += 1
            flags = ",".join(s for s in info["state"] if s in ("hidden", "fullscreen", "maximized"))
            print(f"{'*' if wid == act else ' '}0x{wid:08x}  {info['w']:>4}x{info['h']:<4} "
                  f"@{info['x']:>5},{info['y']:<5} {info['class'][:18]:<18} {info['title'][:80]}  {flags}")
        if not shown:
            print("no windows matched")
        if only is not None:
            print("(access is to one window: only it and its dialogs are listed)")
        print("\nmonitors:")
        for m in c.be.monitors():
            print(f"  {m['index']}: {m['name']:<12} {m['w']}x{m['h']} @{m['x']},{m['y']}"
                  + ("  primary" if m["primary"] else ""))
    return Plan(T("Get the list of open windows (titles) and monitors.",
                  "Получить список открытых окон (заголовки) и мониторов."), run, label="windows")


def plan_select(c, args):
    what = args.what
    if what == "pick":
        def run():
            wid = c.be.pick(args.timeout)
            return set_target(c, core.window_target(c, wid))
        return Plan(T("Choose the window the agent will control.\n\nAfter \"Allow\", LEFT-click the window "
                      "you want (the click itself does not reach the window).\nRight click or Esc cancels.",
                      "Выбрать окно, которым будет управлять агент.\n\nПосле «Разрешить» кликните ЛЕВОЙ "
                      "кнопкой по нужному окну (клик в само окно не попадёт).\nПравый клик или Esc — отмена."),
                    run, select=True, label="select pick")
    if what == "screen":
        t = {"kind": "screen"}
    elif what == "monitor":
        mons = c.be.monitors()
        if args.arg is None:
            m = next((m for m in mons if m["primary"]), mons[0])
        else:
            m = next((m for m in mons if m["name"] == args.arg or str(m["index"]) == args.arg), None)
            if not m:
                raise Fail(f"no monitor {args.arg}; have: " + ", ".join(m["name"] for m in mons))
        t = {"kind": "monitor", "name": m["name"]}
    elif what == "window":
        wid, tab = _find_window(c, args.arg)
        t = core.window_target(c, wid)
        if tab:
            tgt = core.resolve_target(core.probe_ctx(c, t))
            return Plan(f"Выбрать цель для управления: {core.target_name(tgt)} — и переключить в нём вкладку "
                        f"на «{tab}».", lambda: _select_tab(c, t, args.arg), select=True,
                        label=f"select window {args.arg}", target=t)
    elif what == "region":
        try:
            rx, ry, rw, rh = (int(v) for v in (args.arg or "").split(","))
        except ValueError:
            raise Fail("region format: X,Y,W,H in screen pixels (negative X: `select region -- -1920,0,800,600`)")
        t = {"kind": "region", "x": rx, "y": ry, "w": rw, "h": rh}
    tgt = core.resolve_target(core.probe_ctx(c, t))
    return Plan(T(f"Choose the target to control: {core.target_name(tgt)}.",
                  f"Выбрать цель для управления: {core.target_name(tgt)}."), lambda: set_target(c, t),
                select=True, label=f"select {what} {args.arg or ''}".strip(), target=t)


def _find_window(c, arg):
    if not arg:
        raise Fail("select window needs an id (0x...) or a title/class regex")
    clients = c.be.clients()
    if re.fullmatch(r"0x[0-9a-fA-F]+", arg):
        wid = int(arg, 16)
        if wid not in clients:
            wid = c.be.find_client(wid)
        if not wid:
            raise Fail(f"no window {arg}")
        return wid, None
    rx = core.safe_regex(arg)
    matches = []
    for w in clients:
        d = c.be.describe(w)
        if rx.search(d["title"] + " " + d["class"]):
            matches.append(w)
    if not matches:
        hit = _find_tab(c, clients, rx)
        if hit:
            return hit
        raise Fail(f"no window or browser tab matches /{arg}/")
    if len(matches) > 1:
        print(f"note: {len(matches)} windows match, took the topmost; pass the 0x id to be exact", file=sys.stderr)
    return matches[0], None


def _browser_tabs(c, wid):
    import sc_perceive
    import sc_setup
    mod = sc_perceive.backend()
    if not (mod and hasattr(mod, "tabs") and sc_setup.is_browser(c.be.describe(wid))):
        return []
    try:
        return mod.tabs(wid)
    except Exception:
        return []


def _find_tab(c, clients, rx):
    """A browser window whose background tab matches: its title shows only the active tab, so a page the user
    left in another tab is otherwise not found by name. (wid, tab name) or None."""
    for w in clients:
        for tab in _browser_tabs(c, w):
            if rx.search(tab["name"]):
                return w, tab["name"]
    return None


def _select_tab(c, t, arg):
    import sc_perceive
    set_target(c, t, quiet=True)
    rx = core.safe_regex(arg)
    tabs = _browser_tabs(c, t["id"])
    i = next((i for i, tab in enumerate(tabs) if rx.search(tab["name"])), None)
    if i is None:
        raise Fail(f"the tab matching /{arg}/ is gone; `select window 0x{t['id']:x}` and `see`")
    if tabs[i]["selected"]:
        print(f"tab «{tabs[i]['name']}» is already in front")
        return
    if not sc_perceive.backend().switch_tab(t["id"], i):
        raise Fail(f"the browser refused to switch to tab «{tabs[i]['name']}»; click it: "
                   f"`click --text '{tabs[i]['name'][:30]}' --role tab`")
    deadline = time.time() + TAB_SWITCH_WAIT_S
    while time.time() < deadline and tabs[i]["name"][:20] not in c.be.describe(t["id"])["title"]:
        time.sleep(0.1)
    set_target(c, t)  # again: the stored title follows the tab now in front
    core.log(f"switched tab to «{tabs[i]['name']}»")
    print(f"switched to tab «{tabs[i]['name']}»")


def set_target(c, t, quiet=False):
    if t["kind"] == "window":
        if t.get("pid") is None:
            t = core.window_target(c, t["id"])
        t["title"] = c.be.describe(t["id"])["title"]
    c.st["target"] = t
    c.st.pop("last_shot", None)
    c.save()
    tgt = core.resolve_target(c)
    core.log(f"select {json.dumps(t, ensure_ascii=False)}")
    if quiet:
        return
    if core.wayland_note():
        print("note: " + core.wayland_note(), file=sys.stderr)
    print(f"selected {t['kind']}: " + (f"0x{t['id']:x} \"{t['title']}\" " if t["kind"] == "window" else "")
          + f"{tgt['w']}x{tgt['h']} @{tgt['x']},{tgt['y']}")


def plan_shot(c, args):
    tgt = core.resolve_target(c)
    extra = (T(" The window will be brought to the front.", " Окно будет поднято поверх остальных.")
             if tgt["kind"] == "window" else "")

    def run():
        import sc_images
        sc_images.take_shot(c, args)
    return Plan(T(f"Take a screenshot: {core.target_name(tgt)}.{extra}",
                  f"Сделать снимок: {core.target_name(tgt)}.{extra}"), run, label="shot")


def plan_zoom(c, args):
    tgt = core.resolve_target(c)
    if not c.st.get("last_shot"):
        raise Fail("run `shot` first")
    core.clamp_rect(c, tgt, args.x, args.y, args.w, args.h)  # fail now, before asking anyone

    def run():
        import sc_images
        sc_images.zoom_image(c, core.ensure_visible(c, core.resolve_target(c), args), args)
    return Plan(T(f"Take a magnified screenshot of a part: {core.target_name(tgt)}.",
                  f"Сделать увеличенный снимок фрагмента: {core.target_name(tgt)}."), run, label="zoom")


def _press_at(c, args, x, y):
    core.check_point_owner(c, x, y)
    core.glide(c, x, y, getattr(args, "duration", None))
    time.sleep(PRESS_PAUSE)
    core.check_point_owner(c, x, y)  # a popup may have opened while the pointer travelled


def plan_click(c, args):
    _limit(args.count, core.MAX_CLICK_COUNT, "--count")
    tgt, rx, ry = core.to_root(c, args.x, args.y)
    times = {1: "", 2: T(" (double)", " (двойной)"), 3: T(" (triple)", " (тройной)")}[args.count]

    def run():
        core.failsafe(c)
        core.ensure_visible(c, core.resolve_target(c), args)
        _, x, y = core.to_root(c, args.x, args.y)  # after raising: the window may have moved
        _press_at(c, args, x, y)
        for i in range(args.count):
            core.check_paused()
            c.be.button(args.button)
            if i + 1 < args.count:
                time.sleep(0.06)
        core.log(f"click {args.button} x{args.count} shot({args.x:g},{args.y:g}) -> root({x},{y})")
        print(f"clicked {args.button} x{args.count} at {args.x:g},{args.y:g} (screen {x},{y})")
        after_action(c, args)
    return Plan(T(f"{BUTTON_EN[args.button]} click{times} at the point marked in red: "
                  f"{core.target_name(tgt)}.{shot_suffix(args)}",
                  f"Клик {BUTTON_RU[args.button]} кнопкой{times} в точке, отмеченной красным: "
                  f"{core.target_name(tgt)}.{shot_suffix(args)}"), run, [(rx, ry)],
                label=f"click {args.x:g},{args.y:g}")


def plan_move(c, args):
    tgt, rx, ry = core.to_root(c, args.x, args.y)

    def run():
        core.failsafe(c)
        core.ensure_visible(c, core.resolve_target(c), args)
        _, x, y = core.to_root(c, args.x, args.y)
        core.check_point_owner(c, x, y)
        core.glide(c, x, y, args.duration)
        core.log(f"move shot({args.x:g},{args.y:g}) -> root({x},{y})")
        print(f"pointer at {args.x:g},{args.y:g} (screen {x},{y})")
        after_action(c, args)
    return Plan(T(f"Move the pointer (no click) to the marked point: {core.target_name(tgt)}.{shot_suffix(args)}",
                  f"Навести указатель (без клика) на отмеченную точку: {core.target_name(tgt)}.{shot_suffix(args)}"),
                run, [(rx, ry)], label=f"move {args.x:g},{args.y:g}")


def _drag(c, button, a1, b1, a2, b2, duration):
    core.check_point_owner(c, a1, b1)
    core.check_point_owner(c, a2, b2)
    core.glide(c, a1, b1)
    time.sleep(0.08)
    core.check_point_owner(c, a1, b1)
    c.be.button(button, up=False)
    try:
        time.sleep(0.08)
        core.glide(c, a2, b2, duration)  # many apps ignore a drag that teleports
        time.sleep(0.08)
    finally:
        c.be.button(button, down=False)  # never leave a button held down


def plan_drag(c, args):
    tgt, x1, y1 = core.to_root(c, args.x1, args.y1)
    _, x2, y2 = core.to_root(c, args.x2, args.y2)

    def run():
        core.failsafe(c)
        core.ensure_visible(c, core.resolve_target(c), args)
        _, a1, b1 = core.to_root(c, args.x1, args.y1)
        _, a2, b2 = core.to_root(c, args.x2, args.y2)
        _drag(c, args.button, a1, b1, a2, b2, max(args.duration or 0, 0.45))
        core.log(f"drag shot({args.x1:g},{args.y1:g})->({args.x2:g},{args.y2:g}) root({a1},{b1})->({a2},{b2})")
        print(f"dragged {args.x1:g},{args.y1:g} -> {args.x2:g},{args.y2:g}")
        after_action(c, args)
    return Plan(T(f"Drag with the {BUTTON_EN[args.button].lower()} button from point 1 to point 2: "
                  f"{core.target_name(tgt)}.{shot_suffix(args)}",
                  f"Перетащить {BUTTON_RU[args.button]} кнопкой из точки 1 в точку 2: "
                  f"{core.target_name(tgt)}.{shot_suffix(args)}"), run, [(x1, y1), (x2, y2)], label="drag")


def plan_mark(c, args):
    """Select text the way a person does: press at the start, drag to the end, let go."""
    tgt, x1, y1 = core.to_root(c, args.x1, args.y1)
    _, x2, y2 = core.to_root(c, args.x2, args.y2)

    def run():
        core.failsafe(c)
        core.ensure_visible(c, core.resolve_target(c), args)
        _, a1, b1 = core.to_root(c, args.x1, args.y1)
        _, a2, b2 = core.to_root(c, args.x2, args.y2)
        _drag(c, "left", a1, b1, a2, b2, max(0.4, min(1.1, abs(a2 - a1) / 600 + abs(b2 - b1) / 350)))
        core.log(f"mark shot({args.x1:g},{args.y1:g})->({args.x2:g},{args.y2:g})")
        print(f"selected text from {args.x1:g},{args.y1:g} to {args.x2:g},{args.y2:g}")
        after_action(c, args)
    return Plan(T(f"Select text with the mouse from point 1 to point 2: {core.target_name(tgt)}.{shot_suffix(args)}",
                  f"Выделить текст мышью от точки 1 до точки 2: {core.target_name(tgt)}.{shot_suffix(args)}"),
                run, [(x1, y1), (x2, y2)], label="mark")


def plan_scroll(c, args):
    _limit(args.amount, core.MAX_SCROLL, "scroll amount")
    tgt = core.resolve_target(c)
    pts = []
    if args.at:
        _, rx, ry = core.to_root(c, args.at[0], args.at[1])
        pts = [(rx, ry)]
    ru = {"up": "вверх", "down": "вниз", "left": "влево", "right": "вправо"}[args.direction]
    en = args.direction

    def run():
        core.failsafe(c)
        t = core.ensure_visible(c, core.resolve_target(c), args)
        if args.at:
            _, x, y = core.to_root(c, args.at[0], args.at[1])
        else:  # where the pointer is if it is over the target, else the middle of the target
            x, y = c.be.pointer()
            if not (t["x"] <= x < t["x"] + t["w"] and t["y"] <= y < t["y"] + t["h"]):
                x, y = t["x"] + t["w"] // 2, t["y"] + t["h"] // 2
        core.check_point_owner(c, x, y)
        if (x, y) != tuple(c.be.pointer()):
            core.glide(c, x, y)
            time.sleep(PRESS_PAUSE)
        c.be.wheel(args.direction, args.amount, delay=0.07 / c.cfg.get("scroll_speed", 1.0),
                   check=core.make_check(c))
        c.st["scrolled_at"] = time.time()  # find's "scroll there" hints tell a stale hint from a fresh one
        core.log(f"scroll {args.direction} x{args.amount} at {args.at}")
        print(f"scrolled {args.direction} x{args.amount}")
        after_action(c, args)
    where = T(" at the marked point", " в отмеченной точке") if pts else T(" over the target", " над целью")
    return Plan(T(f"Scroll the wheel {en} by {args.amount}{where}: {core.target_name(tgt)}.{shot_suffix(args)}",
                  f"Прокрутить колесом {ru} на {args.amount}{where}: {core.target_name(tgt)}.{shot_suffix(args)}"),
                run, pts, label=f"scroll {args.direction}")


def plan_type(c, args):
    tgt = core.resolve_target(c)
    text = args.text_value
    if len(text) > core.MAX_TYPE:
        raise Fail(f"text is {len(text)} characters; at most {core.MAX_TYPE} per `type`")
    shown = text if len(text) <= 1500 else text[:1500] + T(f"… (+{len(text) - 1500} chars)",
                                                            f"… (+{len(text) - 1500} симв.)")
    newline = ["Shift_L", "Return"] if args.newline == "shift-enter" else ["Return"]

    def run():
        core.failsafe(c)
        core.ensure_visible(c, core.resolve_target(c), args)
        core.ensure_focus(c)
        if getattr(args, "paste", False):
            check = core.make_check(c, focus_every=1)
            check(0)
            core.ensure_focus(c)
            c.be.paste_text(text)
            if args.enter:
                core.ensure_focus(c)
                c.be.press_combo(["Return"])
            core.log(f"paste {len(text)} chars" + (" + Enter" if args.enter else ""))
            print(f"pasted {len(text)} characters" + (" and pressed Enter" if args.enter else ""))
            after_action(c, args)
            return
        delay_ms = args.delay if args.delay is not None else 15 / c.cfg.get("typing_speed", 1.0)
        check = core.make_check(c, focus_every=8)
        lines = text.replace("\r\n", "\n").split("\n")
        for i, line in enumerate(lines):
            if line:
                c.be.type_text(line, delay_ms / 1000, check=check)
            if i + 1 < len(lines):
                check(0)
                core.ensure_focus(c)  # a line break is a keypress too: never into another window
                c.be.press_combo(newline)
        if args.enter:
            core.ensure_focus(c)
            c.be.press_combo(["Return"])
        core.log(f"type {len(text)} chars" + (" + Enter" if args.enter else ""))
        print(f"typed {len(text)} characters" + (" and pressed Enter" if args.enter else ""))
        after_action(c, args)
    key = "Shift+Enter" if args.newline == "shift-enter" else "Enter"
    nl = "" if "\n" not in text else T(f", line breaks as {key}", f", переводы строк — {key}")
    then = T(", then Enter", ", затем Enter") if args.enter else ""
    body = f"{shown.rstrip(chr(10))}{shot_suffix(args)}"
    return Plan(T(f"Type into {core.target_name(tgt)} ({len(text)} chars{nl}{then}):\n\n{body}",
                  f"Напечатать в {core.target_name(tgt)} ({len(text)} симв.{nl}{then}):\n\n{body}"),
                run, label=f"type {len(text)} chars")


def plan_key(c, args):
    _limit(args.repeat, core.MAX_REPEAT, "--repeat")
    tgt = core.resolve_target(c)
    combos = [core.split_combo(k) for k in args.combos]
    for names in combos:
        core.check_combo_allowed(names)

    def run():
        core.failsafe(c)
        core.ensure_visible(c, core.resolve_target(c), args)
        check = core.make_check(c, focus_every=1)  # focus re-checked before every repeat
        for names in combos:
            core.ensure_focus(c)
            c.be.press_combo(names, args.repeat, check=check)
            time.sleep(0.05)
        core.log(f"key {' '.join(args.combos)} x{args.repeat}")
        print(f"pressed {' '.join(args.combos)}" + (f" x{args.repeat}" if args.repeat > 1 else ""))
        after_action(c, args)
    rep = f" ×{args.repeat}" if args.repeat > 1 else ""
    return Plan(T(f"Press the keys {'  '.join(args.combos)}{rep}: {core.target_name(tgt)}.{shot_suffix(args)}",
                  f"Нажать клавиши {'  '.join(args.combos)}{rep}: {core.target_name(tgt)}.{shot_suffix(args)}"),
                run, label=f"key {' '.join(args.combos)}")


def plan_activate(c, args):
    tgt = core.resolve_target(c)

    def run():
        if tgt["kind"] != "window":
            print("target is not a window; nothing to activate")
            return
        print("activated" if c.be.activate(tgt["id"]) else "window manager refused to activate the window")
    return Plan(T(f"Bring to the front and activate {core.target_name(tgt)}.",
                  f"Поднять и сделать активным {core.target_name(tgt)}."), run, label="activate")


def plan_highlight(c, args):
    """Show the user a place on the screen: a glowing box (X Y W H) or a ring (X Y)."""
    tgt = core.resolve_target(c)
    if not c.st.get("last_shot"):
        raise Fail("no screenshot of this target yet; run `shot` first so coordinates mean something")
    s = core.current_scale(c, tgt)
    box = bool(args.w and args.h)
    if box:
        x, y, w, h = core.clamp_rect(c, tgt, args.x, args.y, args.w, args.h)
    else:
        x, y, w, h = core.clamp_rect(c, tgt, args.x, args.y, 1, 1)
    rx, ry = tgt["x"] + round(x / s), tgt["y"] + round(y / s)
    rw, rh = (round(w / s), round(h / s)) if box else (0, 0)
    center = (rx + rw // 2, ry + rh // 2)
    say = core.clean_log_text((args.say or "").strip())[:120]
    if not 0.5 <= args.seconds <= 60:
        raise Fail("--seconds must be 0.5..60")

    def run():
        if args.point:
            core.failsafe(c)
            core.ensure_visible(c, core.resolve_target(c), args)
            core.glide(c, *center, duration=0.5)  # slow enough for the eye to follow
        c.st["highlight"] = {"x": rx, "y": ry, "w": rw, "h": rh, "say": say,
                             "until": time.time() + args.seconds, "id": time.time()}
        c.save()
        core.log(f"highlight {'box' if box else 'point'} root({rx},{ry},{rw},{rh}) {args.seconds}s: {say}")
        print(f"highlighted {'area' if box else 'point'} for {args.seconds:g}s" + (f": {say}" if say else ""))
        after_action(c, args)
    what = "область, отмеченную на превью," if box else "точку, отмеченную на превью,"
    ru = (f"Показать вам {what} светящейся {'рамкой' if box else 'меткой'} на {args.seconds:g} с"
          f"{' и навести туда курсор' if args.point else ''}" + (f" с подписью «{say}»" if say else "")
          + f": {core.target_name(tgt)}.")
    en = (f"Show you the {'area' if box else 'point'} marked in the preview with a glowing "
          f"{'box' if box else 'ring'} for {args.seconds:g} s{' and move the pointer there' if args.point else ''}"
          + (f" with the caption \"{say}\"" if say else "") + f": {core.target_name(tgt)}.")
    return Plan(T(en, ru), run, [center], label="highlight")


def plan_resume(c, args):
    def run():
        core.set_paused(False, "resume")
        core.log("resume: agent allowed to ask again")
        print("resumed: the next command asks for access to the window again")
    # select=True: never auto-approved by a grant, always a fresh question
    return Plan(T("Lift the pause: the agent can ask for permission to act on the screen again.",
                  "Снять паузу: агент снова сможет просить разрешение на действия на экране."), run,
                select=True, label="resume")


def plan_ui(c, args):
    def run():
        import sc_app
        sc_app.run(core, agent=True)  # agent-started: only the in-process app window, never a browser URL
    # select=True: opening the panel (where requests are answered) is never auto-approved
    return Plan(T("Open the ai-screen app (works only on this computer): previews of windows and monitors, "
                  "choosing the target, emergency stop, log.",
                  "Открыть приложение ai-screen (работает только на этом компьютере): превью окон и мониторов, "
                  "выбор цели, стоп-кран, журнал."), run, select=True, label="ui")


PLANNERS = {"windows": plan_windows, "select": plan_select, "shot": plan_shot, "zoom": plan_zoom,
            "click": plan_click, "move": plan_move, "drag": plan_drag, "scroll": plan_scroll,
            "type": plan_type, "key": plan_key, "activate": plan_activate, "highlight": plan_highlight,
            "mark": plan_mark}

# seeing and acting by text (sc_text): fewer screenshots, several steps per turn
import sc_text  # noqa: E402

PLANNERS.update({
    "see": sc_text.plan_see, "find": sc_text.plan_find, "wait": sc_text.plan_wait, "expect": sc_text.plan_expect,
    "click": sc_text.by_text(plan_click, "Click", "Кликнуть по"),
    "move": sc_text.by_text(plan_move, "Move the pointer to", "Навести указатель на"),
    "highlight": sc_text.by_text(plan_highlight, "Show you", "Показать вам"),
    "mark": sc_text.by_text(plan_mark, "Select with the mouse the text of", "Выделить мышью текст"),
    "type": sc_text.plan_type_into(plan_type, plan_click),
})

# web pages fast (sc_web): whole page as text, address, open an address, scroll a place into view
import sc_web  # noqa: E402

PLANNERS.update({"url": sc_web.plan_url, "page": sc_web.plan_page, "goto": sc_web.plan_goto,
                 "reveal": sc_web.plan_reveal})
# commands that mean "the agent is working in the target": they bring the frame up
FRAMED = {"select", "shot", "zoom", "click", "move", "drag", "scroll", "type", "key", "activate", "highlight",
          "mark", "see", "find", "wait", "expect", "url", "page", "goto", "reveal"}
