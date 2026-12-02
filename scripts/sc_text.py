"""Seeing the target as text and acting by text, so the agent needs far fewer screenshots.

see     — the window's controls and text as compact lines with shot coordinates
find    — only the elements matching a text (and where they are if scrolled away)
wait    — until a text appears / disappears, the title matches, a field holds a value, the screen settles
expect  — the same check with a short timeout; meant for `batch`, it stops the chain on a mismatch
--text  — click / move / highlight an element found by its text at the moment of the action
type --into FIELD — click the field, (clear it,) type, read the value back

Elements come from UI Automation (Windows) / AT-SPI (Linux); when a window exposes none
(canvas, games, old toolkits) the text comes from OCR of the target instead.
"""

import argparse
import re
import time

import sc_core as core
import sc_perceive as sp
from sc_common import Fail
from sc_core import Plan
from sc_i18n import T

EXIT_NOT_MET = 4
POLL_S = 0.15
OCR_EVERY_S = 1.2       # OCR is slower: poll it less often while waiting
OCR_MAX_SIDE = 2000     # OCR input size: big enough for small UI text, small enough to be quick
SUMMARY_LINES = 25      # elements shown when a check fails, so the agent can re-plan without a shot
CANDIDATES_SHOWN = 6
ONE_LINE_MAX_H = 28     # shot px: taller elements are paragraphs, selected corner to corner


class NotMet(Fail):
    """A wait/expect/find condition was not met (exit 4): re-plan, it is not an error of the tool."""


# ---------------------------------------------------------------- reading the target

def _hwnd_for(c, tgt):
    """The window whose controls we read: the target, or for a screen/monitor target the active window on it."""
    if tgt["kind"] == "window":
        return tgt["id"]
    fg = c.be.active()
    if fg:
        d = c.be.describe(fg)
        cx, cy = d["x"] + d["w"] // 2, d["y"] + d["h"] // 2
        if tgt["x"] <= cx < tgt["x"] + tgt["w"] and tgt["y"] <= cy < tgt["y"] + tgt["h"]:
            return fg
    raise Fail("no active window inside the target to read; `select window …` (or click into one) first")


def _ocr_elements(c, tgt, args=None):
    import sc_images
    import sc_ocr
    if not sc_ocr.ensure(core.log):  # fetched once without root where possible
        return []
    tgt = core.ensure_visible(c, tgt, args or argparse.Namespace(no_activate=False))
    img = sc_images.grab(c, tgt)
    k = min(1.0, OCR_MAX_SIDE / max(img.size))
    if k < 1.0:
        img = img.resize((round(img.width * k), round(img.height * k)))
    try:
        lines = sc_ocr.ocr(img)
    except Exception as e:  # OcrError, PowerShell policy/timeout, no OCR language: no text, not a crash
        core.log(f"ocr failed: {type(e).__name__}: {e}")
        return []
    return sp.ocr_elements(lines, tgt["x"], tgt["y"], k)


BROWSER_TREE_RETRIES, BROWSER_TREE_PAUSE_S = 4, 0.35
FRAME_ROLES = ("window", "pane", "titlebar", "document", "frame", "group")


def _has_content(els, tgt):
    title = sp.norm(tgt.get("title"))
    return any(e.get("role") not in FRAME_ROLES or (e.get("name") and sp.norm(e.get("name")) != title)
               for e in els)


def read_elements(c, tgt, ocr="auto", offscreen=False, args=None):
    """(elements in screen px, source) — source is "uia"/"atspi", "ocr" or "none"."""
    mod = sp.backend()
    els, src = [], "none"
    if mod and ocr != "only":
        try:
            els = mod.elements(_hwnd_for(c, tgt), include_offscreen=offscreen)
            if not els and tgt["kind"] == "window":
                import sc_setup
                # Firefox builds its tree only when first asked: the first answer is empty, ~0.5 s later full
                for _ in range(BROWSER_TREE_RETRIES if sc_setup.is_browser(tgt) else 0):
                    time.sleep(BROWSER_TREE_PAUSE_S)
                    els = mod.elements(_hwnd_for(c, tgt), include_offscreen=offscreen)
                    if els:
                        break
            if not _has_content(els, tgt):  # only the frame: a Chromium page without accessibility
                els = []
            src = "uia" if core.IS_WIN else "atspi"
        except OSError as e:
            core.log(f"accessibility read failed: {e}")
        if tgt["kind"] != "window":  # a region/monitor grant covers only what lies inside it
            els = [e for e in els if sp.visible_in(e, tgt)]
    if not els and ocr in ("auto", "only"):
        els = _ocr_elements(c, tgt, args)
        src = "ocr" if els else src
    return [_one_line(e) for e in els], src


def _one_line(el):
    """Screen text is untrusted: one line per field, so a page cannot inject lines into our output
    (e.g. a fake "image: <path>" line that a wrapper would act on)."""
    out = dict(el)
    for k in ("name", "value", "aid"):
        if isinstance(out.get(k), str):
            out[k] = " ".join(out[k].split())
    return out


def why_unreadable(c, tgt):
    """Why a window gave no text, and what makes it readable: so the agent does not fall into slow,
    shot-only work believing the window is a canvas, and can tell the user the one-time fix."""
    import sc_ocr
    import sc_setup
    tips = []
    if sp.backend() is None:
        tips.append("accessibility (AT-SPI) is not available: sudo apt install python3-gi gir1.2-atspi-2.0"
                    if not core.IS_WIN else "UI Automation is not available")
    elif sc_setup.is_browser(tgt):
        chromium = sc_setup.is_chromium(tgt)
        need = sc_setup.missing()
        if ("chromium" if chromium else "desktop") in need:
            tips.append(sc_setup.report(sc_setup.offer_browser_text()))
        elif chromium and not sc_setup.started_with_flag((c.st.get("target") or {}).get("pid")):
            tips.append(f"this browser was started without {sc_setup.FLAG}: ask the user to close it completely "
                        "and open it again from the menu (the menu launcher now adds the flag)")
    if not sc_ocr.ensure(core.log):
        tips.append("no OCR engine: " + ("install tesseract-ocr tesseract-ocr-rus with the package manager"
                                         if not core.IS_WIN else "Windows OCR / PowerShell is unavailable"))
    return tips


def front(c, args):
    """The target, raised if it is a window (unless --no-activate), with its current rectangle."""
    return core.ensure_visible(c, core.resolve_target(c), args)


def focused_in(c, tgt):
    """The focused element, but only when it is inside the target: focus elsewhere is not ours to read."""
    mod = sp.backend()
    f = mod.focused() if mod else None
    if not f:
        return None
    if tgt["kind"] == "window":
        want = (c.st.get("target") or {}).get("pid") or c.be.process_ident(tgt["id"])[0]
        return f if f.get("pid") == want else None
    return f if sp.visible_in(f, tgt) else None


def ensure_coords(c, tgt):
    """Make shot coordinates usable without an image: a virtual `last_shot` at the current scale."""
    s = core.current_scale(c, tgt)
    last = c.st.get("last_shot") or {}
    if (last.get("target_w"), last.get("target_h")) != (tgt["w"], tgt["h"]):
        c.st.setdefault("max_side", core.DEFAULT_MAX_SIDE)
        c.st["last_shot"] = {"path": None, "w": round(tgt["w"] * s), "h": round(tgt["h"] * s), "scale": s,
                             "target_w": tgt["w"], "target_h": tgt["h"], "time": time.time()}
    return lambda p: ((p[0] - tgt["x"]) * s, (p[1] - tgt["y"]) * s)


def summary(c, tgt, els, limit=SUMMARY_LINES):
    to_shot = ensure_coords(c, tgt)
    pick = [e for e in els if e.get("role") in sp.INTERACTIVE or e.get("focused")] or els
    lines = [sp.format_line(i, e, to_shot) for i, e in enumerate(pick[:limit], 1)]
    more = len(pick) - limit
    return "\n".join(lines) + (f"\n… {more} more (`see --filter …`)" if more > 0 else "")


# ---------------------------------------------------------------- locating one element by text

def _ambiguous(c, tgt, q, ms):
    to_shot = ensure_coords(c, tgt)
    lines = [f"  --nth {i}: " + sp.format_line(i, m, to_shot) for i, m in enumerate(ms[:CANDIDATES_SHOWN], 1)]
    return Fail(f"{len(ms)} elements match «{q}» equally well; add --nth N or --role:\n" + "\n".join(lines))


def _dedupe(ms):
    seen, out = set(), []
    for m in ms:
        key = (m["x"], m["y"], m["w"], m["h"])
        if key not in seen:
            seen.add(key)
            out.append(m)
    return out


HINT_REPEAT_S = 300   # the same "scroll there" hint again within this time, after a scroll: a stale hint
HINT_SAME_PX = 60


def _scroll_hint(c, tgt, query, role, args):
    """Where a match outside the view is, as advice; None if there is none.

    Of several copies the nearest to the view is taken (a collapsed menu or a template far above the page
    is not where to scroll). When the agent scrolled and the same hint comes back unchanged, scrolling does
    not move that copy: it is hidden, and the advice says so instead of sending the agent round again."""
    hidden = sp.match(read_elements(c, tgt, ocr="never", offscreen=True, args=args)[0], query, role)
    out = [h for h in hidden if sp.offscreen_hint(h, tgt)]
    if not out:
        return None
    best_score = max(h["score"] for h in out)
    h = min((h for h in out if h["score"] == best_score), key=lambda e: sp.offscreen_distance(e, tgt))
    hint = sp.offscreen_hint(h, tgt)
    where, dist = hint.split(" by ~")[0], sp.offscreen_distance(h, tgt)
    prev = c.st.get("scroll_hint") or {}
    stale = (prev.get("q") == query and prev.get("where") == where and abs(prev.get("px", -1e9) - dist) < HINT_SAME_PX
             and time.time() - prev.get("t", 0) < HINT_REPEAT_S and c.st.get("scrolled_at", 0) > prev.get("t", 0))
    c.st["scroll_hint"] = {"q": query, "where": where, "px": dist, "t": time.time()}
    c.save()
    if stale:
        return (f"it is reported {hint} again although the page was scrolled since: that copy does not move with "
                f"the page, so it is hidden (a collapsed menu, a sticky header, a template), not a place to scroll "
                f"to. `see --all --filter '{query}'` lists every copy with its place; the list may also not have "
                "loaded it yet (scroll on, then `wait --text`)")
    return (f"{hint}. `reveal --text '{query}'` scrolls there (click/mark/highlight --text do it by themselves)"
            + (f"; {len(out)} copies are out of view, this is the nearest" if len(out) > 1 else ""))


def locate(c, tgt, query, role=None, nth=None, args=None):
    """The element matching `query` now, in screen px. Fail (with a hint) if none, several or scrolled away."""
    els, src = read_elements(c, tgt, ocr="never", args=args)
    ms = sp.match(els, query, role)
    if not ms and els:  # the page reads as text: scrolled away is far likelier than painted, and cheaper to check
        hint = _scroll_hint(c, tgt, query, role, args)
        if hint:
            raise NotMet(f"«{query}» is not in view: {hint}")
    if not ms:
        ocr_els = _ocr_elements(c, tgt, args)
        ms = sp.match(ocr_els, query, None if role in (None, "text") else role) if ocr_els else []
        if not ms and ocr_els and role:
            ms = sp.match(ocr_els, query)  # OCR has no roles: fall back to the text alone
        src = "ocr" if ms else src
    if not ms:
        hint = _scroll_hint(c, tgt, query, role, args)
        if hint:
            raise NotMet(f"«{query}» is not in view: {hint}")
        raise NotMet(f"nothing matching «{query}»" + (f" with role {role}" if role else "")
                     + f" in the target (read via {src}). `see` lists what is there; `shot` if it is graphics")
    if nth is not None:
        picked = sp.match(ms, query, role, nth)
        if not picked:
            raise Fail(f"--nth {nth}: only {len(ms)} matches for «{query}»")
        best = picked[0]
    else:
        top = _dedupe([m for m in ms if m["score"] == ms[0]["score"]])
        if len(top) > 1:
            raise _ambiguous(c, tgt, query, top)
        best = top[0]
    if not best.get("enabled", True):
        raise NotMet(f"«{best.get('name') or query}» is disabled right now")
    if src != "ocr":
        best["covers"] = sp.covers(best, els)
    return best


# ---------------------------------------------------------------- see / find

def plan_see(c, args):
    tgt = core.resolve_target(c)
    rx = core.safe_regex(args.filter) if args.filter else None

    def run():
        t = front(c, args)
        els, src = read_elements(c, t, ocr="only" if args.ocr else "auto", offscreen=args.all, args=args)
        title = sp.norm(t.get("title"))
        if title:  # the window's own root pane/document repeat the title: noise for the reader
            els = [e for e in els if not (e.get("role") in ("pane", "document", "window")
                                          and sp.norm(e.get("name")) == title)]
        if args.role:
            els = [e for e in els if sp._role_ok(e.get("role", ""), args.role)]
        if rx:
            els = [e for e in els if rx.search(f"{e.get('name') or ''} {e.get('value') or ''} {e.get('aid') or ''}")]
        to_shot = ensure_coords(c, t)
        c.save()
        last = c.st["last_shot"]
        print(f"{core.target_name(t)}: {len(els)} elements via {src}; "
              f"coordinates = shot px ({last['w']}x{last['h']}), pass them to click/move/highlight")
        if not els and (rx or args.role):
            print("no element matches the filter (the window itself is readable: `see` without it)")
            return
        if not els:
            tips = why_unreadable(c, t)
            if not tips:
                print("nothing readable: the window draws graphics only (canvas/game) — use `shot`")
                return
            print("NO TEXT READING for this window, so --text/find/expect/wait --text cannot work here:")
            for tip in tips:
                print(f"  - {tip}")
            print("tell the user this one-time fix; until then work from images, few rounds: "
                  "action --shot, or a batch of actions ending in `shot --region X Y W H`")
            return
        shown, footer = sp.page_of(els, getattr(args, "offset", 0), args.limit)
        for i, e in enumerate(shown, getattr(args, "offset", 0) + 1):
            print(sp.format_line(i, e, to_shot, getattr(args, "full", False)))
        if footer:
            print(footer)
    return Plan(T(f"Read the text and controls (no screenshot): {core.target_name(tgt)}.",
                  f"Прочитать текст и элементы управления (без снимка): {core.target_name(tgt)}."), run, label="see")


def plan_find(c, args):
    tgt = core.resolve_target(c)

    def run():
        t = front(c, args)
        to_shot = ensure_coords(c, t)
        c.save()
        els, _ = read_elements(c, t, ocr="never", args=args)
        ms = _dedupe(sp.match(els, args.query, args.role))
        if not ms:  # OCR fallback and "scrolled away" hints live in locate(); it raises NotMet if absent
            try:
                ms = [locate(c, t, args.query, args.role, None, args)]
            except NotMet:
                raise
            except Fail:  # several equally good OCR hits: list them all
                ms = _dedupe(sp.match(_ocr_elements(c, t, args), args.query))
        for i, m in enumerate(ms[:args.limit], 1):
            print(sp.format_line(i, m, to_shot, getattr(args, "full", False)))
        if len(ms) > args.limit:
            print(f"… {len(ms) - args.limit} more matches")
    return Plan(T(f"Find \"{args.query}\" among the elements (no screenshot): {core.target_name(tgt)}.",
                  f"Найти «{args.query}» среди элементов (без снимка): {core.target_name(tgt)}."), run, label="find")


# ---------------------------------------------------------------- wait / expect

def _condition(args):
    """(kind, English description, Russian description) of what wait/expect waits for."""
    if args.stable:
        return "stable", "the screen stops changing", "экран перестанет меняться"
    if args.text:
        return "text", f"\"{args.text}\" appears", f"появится «{args.text}»"
    if args.gone:
        return "gone", f"\"{args.gone}\" disappears", f"исчезнет «{args.gone}»"
    if args.title:
        return "title", f"the window title matches /{args.title}/", f"заголовок окна совпадёт с /{args.title}/"
    if args.value:
        return ("value", f"the field \"{args.value[0]}\" holds \"{args.value[1]}\"",
                f"в поле «{args.value[0]}» будет «{args.value[1]}»")
    if args.focused:
        return ("focused", f"the focus is on \"{args.focused}\"", f"фокус будет на элементе «{args.focused}»")
    raise Fail("wait/expect needs one of --text, --gone, --title, --value FIELD TEXT, --focused ROLE, --stable")


def _check_once(c, t, kind, args, use_ocr):
    """(met, what_was_seen) for one poll."""
    if kind == "title":
        title = c.be.describe(t["id"])["title"] if t["kind"] == "window" else ""
        return bool(core.safe_regex(args.title).search(title)), f"title «{title}»"
    if kind == "focused":
        f = focused_in(c, t)
        ok = bool(f) and (sp._role_ok(f.get("role", ""), args.focused)
                          or sp.norm(args.focused) in sp.norm(f.get("name")))
        return ok, f"focused: {f.get('role')} «{f.get('name')}»" if f else "focus is not in the target"
    els, src = read_elements(c, t, ocr="auto" if use_ocr else "never", args=args)
    if src == "none":  # nothing readable on this poll (OCR only runs every OCR_EVERY_S): no verdict
        return False, None
    if kind == "value":
        field, want = args.value
        ms = sp.match(els, field, args.role or None)
        val = (ms[0].get("value") or "") if ms else None
        return (val is not None and sp.norm(want) in sp.norm(val)), (f"«{field}» = «{val}»" if ms else
                                                                     f"no field «{field}»")
    q = args.text if kind == "text" else args.gone
    ms = sp.match(els, q, args.role)
    if not ms and use_ocr and src != "ocr":  # drawn text the tree does not expose: agree with click --text
        ms = sp.match(_ocr_elements(c, t, args), q)
    ms = [m for m in ms if m.get("role") != "text(ocr)" or sp.visible_in(m, t)]
    return (bool(ms) if kind == "text" else not ms), (ms[0] if ms else None)


def plan_wait(c, args, default_timeout=10.0, verb="wait"):
    tgt = core.resolve_target(c)
    kind, en, ru = _condition(args)
    timeout = args.timeout if args.timeout is not None else default_timeout
    if not 0 <= timeout <= 120:
        raise Fail("--timeout must be 0..120 seconds")

    def run():
        t = front(c, args)
        t0 = time.time()
        if kind == "stable":
            import sc_images
            ms, settled = sc_images.wait_stable(c, t, int(timeout * 1000))
            if not settled:
                raise NotMet(f"{verb}: the screen was still changing after {timeout:g}s (animation, video, loading)")
            print(f"screen settled after {ms} ms")
            return
        deadline, next_ocr, seen = t0 + timeout, t0, None
        while True:
            core.check_paused()
            use_ocr = time.time() >= next_ocr
            if use_ocr:
                next_ocr = time.time() + OCR_EVERY_S
            met, seen = _check_once(c, t, kind, args, use_ocr)
            if met:
                break
            if time.time() >= deadline:
                els, src = read_elements(c, t, ocr="auto", args=args)
                c.save()
                raise NotMet(f"{verb}: not met after {timeout:g}s — {en}. Last seen: "
                             f"{seen if isinstance(seen, str) else (seen or {}).get('name', 'no match')}\n"
                             f"what is on screen now (via {src}):\n{summary(c, t, els)}")
            time.sleep(POLL_S)
        took = int((time.time() - t0) * 1000)
        if isinstance(seen, dict):
            to_shot = ensure_coords(c, t)
            c.save()
            print(f"ok after {took} ms: " + sp.format_line(1, seen, to_shot))
        else:
            print(f"ok after {took} ms" + (f": {seen}" if seen else ""))
    return Plan(T(f"Wait (up to {timeout:g} s) until {en}: {core.target_name(tgt)}.",
                  f"Подождать (до {timeout:g} с), пока {ru}: {core.target_name(tgt)}."), run, label=f"{verb} {kind}")


def plan_expect(c, args):
    return plan_wait(c, args, default_timeout=2.0, verb="expect")


# ---------------------------------------------------------------- acting on an element found by text

def _point_args(args, x, y):
    return argparse.Namespace(**{**vars(args), "x": x, "y": y, "text_q": None})


def by_text(planner, what_en, what_ru):
    """Wrap a coordinate planner: with --text it finds the element when the step runs (also in a batch)."""
    def plan(c, args):
        q = getattr(args, "text_q", None)
        if not q:
            need = ("x1", "y1", "x2", "y2") if args.cmd == "mark" else ("x", "y")
            if any(getattr(args, n, None) is None for n in need):
                raise Fail(f"`{args.cmd}` needs {' '.join(n.upper() for n in need)} or --text 'label'")
            return planner(c, args)
        tgt = core.resolve_target(c)
        points = []
        import sc_gate
        try:  # a preview point for the permission dialog (no OCR: in a batch it may not be there yet);
            # under a live grant there is no dialog, and reading the page here would only cost time
            if not sc_gate.auto_approves(c):
                ms = sp.match(read_elements(c, tgt, ocr="never", args=args)[0], q, args.role, args.nth)
                if ms:
                    points = [tuple(round(v) for v in sp.center(ms[0]))]
        except (Fail, OSError):
            pass

        def run():
            t = front(c, args)
            try:
                el = locate(c, t, q, args.role, args.nth, args)
            except NotMet as e:
                if "not in view" not in str(e):
                    raise
                import sc_web  # scrolled away: scroll there with the wheel, like a person would
                sc_web.reveal_to(c, t, q, args.role, args.nth, args)
                t = core.resolve_target(c)
                el = locate(c, t, q, args.role, args.nth, args)
            to_shot = ensure_coords(c, t)
            x, y = to_shot(sp.click_point(el, t))
            ns = _point_args(args, x, y)
            x0, y0 = to_shot((el["x"], el["y"]))
            x1, y1 = to_shot((el["x"] + el["w"], el["y"] + el["h"]))
            if args.cmd == "highlight" and ns.w is None:
                ns.x, ns.y, ns.w, ns.h = x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)
            if args.cmd == "mark":  # from just inside the first letter to just inside the last one
                inset = min(6.0, (y1 - y0) / 4)
                one_line = (y1 - y0) <= ONE_LINE_MAX_H
                ns.x1, ns.x2 = x0 + 1, x1 - 1
                ns.y1, ns.y2 = (y, y) if one_line else (y0 + inset, y1 - inset)
            print(f"found {el.get('role')} «{el.get('name') or el.get('value') or q}» at {x:.0f},{y:.0f}")
            planner(c, ns).run()
        return Plan(T(f"{what_en} the element \"{q}\": {core.target_name(tgt)}.",
                      f"{what_ru} элемент «{q}»: {core.target_name(tgt)}."), run, points, label=f"{args.cmd} «{q}»")
    return plan


def _digits_letters(s):
    return "".join(ch for ch in str(s).casefold() if ch.isalnum())


def sticks(typed, value):
    """Does the field show the typed text? Masks reformat it ("15000" -> "15 000 ₽", "от 15 000"), so
    only letters and digits are compared."""
    want = _digits_letters(typed)
    return not want or want in _digits_letters(value)


def plan_type_into(type_planner, click_planner):
    """type --into FIELD [--clear]: click the field, select all if asked, type, read back."""
    def plan(c, args):
        field = getattr(args, "into", None)
        if not field:
            if getattr(args, "clear", False):
                raise Fail("--clear works only with --into FIELD")
            return type_planner(c, args)
        tgt = core.resolve_target(c)
        inner = type_planner(c, args)  # validates the text and builds the dialog wording

        def run():
            t = front(c, args)
            el = None
            for role in ("edit", None):  # the field itself, then a label next to it, a combobox …
                try:
                    el = locate(c, t, field, role, None, args)
                    break
                except NotMet as e:
                    if "not in view" in str(e):  # scrolled away: scroll there with the wheel first
                        import sc_web
                        sc_web.reveal_to(c, t, field, role, None, args)
                        t = core.resolve_target(c)
                        el = locate(c, t, field, role, None, args)
                        break
                    if role is None:
                        raise
            to_shot = ensure_coords(c, t)
            x, y = to_shot(sp.click_point(el, t))
            click = argparse.Namespace(cmd="click", x=x, y=y, button="left", count=1, duration=None, shot=False,
                                       wait=0, grid=False, no_activate=False, text_q=None)
            click_planner(c, click).run()
            before = focused_in(c, t)
            was_empty = not (before and (before.get("value") or "").strip())
            if args.clear:
                core.ensure_focus(c)
                c.be.press_combo(["Control_L", "a"])
                time.sleep(0.05)
            type_planner(c, args).run()
            f = focused_in(c, t)
            if f and not f.get("password"):
                value = f.get("value") or ""
                if (not getattr(args, "paste", False) and "\n" not in args.text_value
                        and not sticks(args.text_value, value) and (args.clear or was_empty)):
                    # an input mask (price, phone, date) ate characters: replace the field's text by pasting
                    print(f"field «{field}» took «{value[:80]}» instead of the typed text; pasting it instead")
                    core.ensure_focus(c)
                    c.be.press_combo(["Control_L", "a"])
                    time.sleep(0.05)
                    c.be.paste_text(args.text_value)
                    if args.enter:
                        c.be.press_combo(["Return"])
                    core.log(f"type into «{field}»: typed text did not stick, pasted instead")
                    time.sleep(0.15)
                    f = focused_in(c, t) or f
                    value = f.get("value") or ""
                print(f"field «{field}» now: «{value[:200]}»")
                if not sticks(args.text_value, value):
                    print(f"note: the field shows something else than the text; check it (`see --filter '{field}'`)")
        return Plan(T(f"Click the field \"{field}\"{' and clear it' if args.clear else ''}, then: {inner.text}",
                      f"Кликнуть в поле «{field}»{' и очистить его' if args.clear else ''}, затем: {inner.text}"),
                    run, label=f"type into «{field}»")
    return plan
