"""Web pages, fast: the whole page as text, the address, opening an address, bringing a place into view.

url               — the address of the page in the target browser window
page [--grep RE]  — every text/link/button of the page, also the parts scrolled out of view, with where
                    they are ("↓ ~1240 px"): what F12 would show, read in one call, logged-in pages too
goto URL          — Ctrl+L, type the address, Enter, wait for the page (http/https only)
reveal --text T   — scroll with the wheel, visibly, until T is in the middle of the page

`click/highlight/mark --text` scroll to a found element by themselves (reveal_to) when it is out of view.
"""

import re
import time

import sc_core as core
import sc_perceive as sp
import sc_text as st
from sc_common import Fail
from sc_core import Plan
from sc_i18n import T

ADDRESS_NAMES = ("address and search bar", "адресная строка", "search or enter address", "search with google or enter address",
                 "введите поисковый запрос или адрес", "поиск или адрес", "address bar")
URL_RE = re.compile(r"^[a-z][a-z0-9+.-]*:(//)?\S+$|^[\w.-]+\.[a-z]{2,}(:\d+)?(/\S*)?$", re.I)
SAFE_SCHEMES = ("http://", "https://")
# goto types an address and presses Enter: that must land in a browser, never in a shell
BROWSER_RE = re.compile(r"firefox|navigator|floorp|\bzen\b|thorium|cromite|mullvad.?browser|qutebrowser|midori|"
                        r"chrom|yandex|msedge|\bedge\b|brave|opera|vivaldi|librewolf|waterfox|"
                        r"tor ?browser|epiphany|falkon|palemoon|seamonkey|browser\.exe", re.I)
TERMINAL_RE = re.compile(r"term|alacritty|kitty|konsole|tilix|guake|terminator|wezterm|foot\b|st-256|"
                         r"cmd\.exe|powershell|pwsh|conhost|windowsterminal|putty|mintty|mobaxterm|"
                         r"winbox|remmina|ssh", re.I)
PAGE_TEXT_MAX = 300      # characters of one element shown by `page`
REVEAL_STEPS = 20        # wheel bursts (and settle checks) before giving up
WHEEL_PX = 100           # page pixels per wheel click in Chromium/Firefox at 100 % (a guess; we re-read anyway)
MAX_TICKS = 10
SETTLE_S = 1.2           # smooth scrolling in Chromium/Edge takes a few hundred ms to finish
SETTLE_POLL_S = 0.12
FOCUS_WAIT_S = 1.0       # for the address bar to report focus after Ctrl+L
JUMP_SCREENS = 2         # farther than this: jump there through accessibility, then finish with the wheel
GOTO_TIMEOUT_S = 20


# ---------------------------------------------------------------- reading the browser

def document_of(els):
    """The biggest `document` element: the page itself (not a frame inside it)."""
    docs = [e for e in els if e.get("role") == "document"]
    return max(docs, key=lambda e: e["w"] * e["h"]) if docs else None


def address_bar(els):
    for e in els:
        if e.get("role") in ("edit", "combobox") and any(n in sp.norm(e.get("name")) for n in ADDRESS_NAMES):
            return e
    doc = document_of(els)
    top = doc["y"] if doc else None
    for e in els:  # a toolbar edit above the page whose value looks like an address
        if e.get("role") == "edit" and URL_RE.match((e.get("value") or "").strip()) \
                and (top is None or e["y"] + e["h"] <= top + 2):
            return e
    return None


def current_url(els):
    doc = document_of(els)
    for v in ((doc or {}).get("value"), (address_bar(els) or {}).get("value")):
        v = (v or "").strip()
        if v and URL_RE.match(v):
            return v
    return None


def _page_rect(t, els):
    doc = document_of(els)
    if doc and doc["w"] > 50 and doc["h"] > 50:
        return {k: doc[k] for k in ("x", "y", "w", "h")}
    return {k: t[k] for k in ("x", "y", "w", "h")}


def _where(el, view):
    if sp.visible_in(el, view):
        return None
    cy = el["y"] + el["h"] / 2
    if cy >= view["y"] + view["h"]:
        return f"↓ ~{round(cy - view['y'] - view['h'], -1):.0f}px"
    if cy < view["y"]:
        return f"↑ ~{round(view['y'] - cy, -1):.0f}px"
    return "→" if el["x"] >= view["x"] + view["w"] else "←"


# ---------------------------------------------------------------- url / page

def plan_url(c, args):
    tgt = core.resolve_target(c)

    def run():
        t = st.front(c, args)
        els, _ = st.read_elements(c, t, ocr="never", args=args)
        url = current_url(els)
        print(f"url: {url}" if url else "url: unknown (not a browser, or the address bar is hidden)")
        if t["kind"] == "window":
            print(f"title: {t.get('title', '')}")
    return Plan(T(f"Get the address of the open page: {core.target_name(tgt)}.",
                  f"Узнать адрес открытой страницы: {core.target_name(tgt)}."), run, label="url")


def plan_page(c, args):
    tgt = core.resolve_target(c)
    rx = core.safe_regex(args.grep) if args.grep else None

    def run():
        t = st.front(c, args)
        visible, src = st.read_elements(c, t, ocr="never", args=args)
        if not visible:
            raise st.NotMet("no page text readable (not a browser page, or graphics only); use `see`/`shot`")
        view = _page_rect(t, visible)
        chrome = {(e["x"], e["y"], e["w"], e["h"], e.get("name")) for e in visible if not sp.visible_in(e, view)}
        allels, _ = st.read_elements(c, t, ocr="never", offscreen=True, args=args)
        to_shot = st.ensure_coords(c, t)
        c.save()
        out, last = [], None
        for e in allels:
            key = (e["x"], e["y"], e["w"], e["h"], e.get("name"))
            name = " ".join(str(e.get("name") or e.get("value") or "").split())
            if key in chrome or not name or e.get("role") in ("document", "pane", "window") or name == last:
                continue
            last = name
            if rx and not rx.search(name):
                continue
            where = _where(e, view)
            if where is None:
                cx, cy = to_shot(sp.center(e))
                where = f"{cx:.0f},{cy:.0f}"
            txt = name if getattr(args, "full", False) or len(name) <= PAGE_TEXT_MAX else name[:PAGE_TEXT_MAX - 1] + "…"
            href = e.get("value") if e.get("role") in ("link", "hyperlink") else None
            if href and href != name and (getattr(args, "full", False) or "://" in str(href)):
                txt += f" → {' '.join(str(href).split())}"
            out.append(f"{e.get('role')} [{where}] {txt}")
        print(f"page: {current_url(visible) or '?'} — {len(out)} items via {src}; "
              "[x,y] = on screen (shot px), [↓ ~N px] = scroll down to see it")
        shown, footer = sp.page_of(out, getattr(args, "offset", 0), args.limit)
        for ln in shown:
            print(ln)
        if footer:
            print(footer)
    return Plan(T(f"Read all text of the page, including the part not scrolled to yet: {core.target_name(tgt)}.",
                  f"Прочитать весь текст страницы, включая не прокрученную часть: {core.target_name(tgt)}."),
                run, label="page")


# ---------------------------------------------------------------- goto

def normalize_url(raw):
    u = raw.strip()
    # a scheme is "name:" not followed by a digit ("localhost:3000" is a host with a port)
    if re.match(r"^[a-z][a-z0-9+.-]*:(?!\d)", u, re.I) and not u.lower().startswith(SAFE_SCHEMES):
        raise Fail(f"only http(s) addresses can be opened: {raw}")
    if not u.lower().startswith(SAFE_SCHEMES):  # local servers rarely have TLS; the internet does
        host = re.split(r"[/:?#]", u, maxsplit=1)[0].lower()
        local = host in ("localhost", "0.0.0.0") or host.endswith(".local") or re.fullmatch(r"[\d.]+", host)
        u = ("http://" if local else "https://") + u
    if re.search(r"\s", u) or len(u) > 2000:
        raise Fail(f"not an address: {raw}")
    return u


def _same_address(shown, url):
    """Does the address bar text correspond to `url`? Browsers drop the scheme and a trailing slash."""
    def strip(u):  # browsers also show %-escapes decoded (Cyrillic paths)
        from urllib.parse import unquote
        return re.sub(r"^[a-z]+://", "", unquote(u.strip()).lower()).rstrip("/")
    return bool(shown) and (strip(shown) == strip(url) or strip(shown).startswith(strip(url)))


def _front_class(c, t):
    """Program/class of the window the keys will reach."""
    if t["kind"] == "window":
        return f"{t.get('class', '')} {t.get('title', '')}"
    fg = c.be.active()
    if not fg:
        return ""
    d = c.be.describe(fg)
    return f"{d.get('class', '')} {d.get('title', '')}"


def ensure_browser(c, t, els):
    """goto presses Enter after the address: refuse anything that is not clearly a browser.

    In a terminal an "address" like https://x/$(cmd) would run as a shell command.
    """
    who = _front_class(c, t)
    if TERMINAL_RE.search(who) and not BROWSER_RE.search(who.split(" ", 1)[0]):
        raise Fail(f"goto refused: the window in front looks like a terminal/remote console ({who.strip()[:60]}); "
                   "it only types addresses into a browser")
    if address_bar(els) is None and not BROWSER_RE.search(who):
        raise Fail(f"goto works only in a browser window; no address bar found in «{who.strip()[:60]}»")


def plan_goto(c, args):
    url = normalize_url(args.url)
    tgt = core.resolve_target(c)

    def run():
        t = st.front(c, args)
        els = st.read_elements(c, t, ocr="never", args=args)[0]
        ensure_browser(c, t, els)
        before = current_url(els)
        core.failsafe(c)
        core.ensure_focus(c)
        for attempt in (1, 2):
            c.be.press_combo(["Control_L", "l"])
            time.sleep(0.12)
            core.ensure_focus(c)
            c.be.press_combo(["Control_L", "a"])  # replace whatever is in the address bar, all of it
            c.be.type_text(url, 0.004 / c.cfg.get("typing_speed", 1.0), check=core.make_check(c, focus_every=16))
            deadline = time.time() + FOCUS_WAIT_S  # the tree shows the last keys a moment after they land
            while True:
                time.sleep(0.05)
                bar = address_bar(st.read_elements(c, core.resolve_target(c), ocr="never", args=args)[0])
                typed = ((bar or {}).get("value") or "").strip()
                if not bar or _same_address(typed, url) or time.time() > deadline:
                    break
            # the bar may hide "https://" or show a suggestion; it must at least hold what we typed
            if not bar or _same_address(typed, url):
                break
            if attempt == 2:
                c.be.press_combo(["Escape"])
                raise Fail(f"the address bar holds «{typed[:120]}» instead of {url}; not opening it")
        c.be.press_combo(["Delete"])  # drop the browser's inline autocompletion, so Enter opens our address
        c.be.press_combo(["Return"])
        core.log(f"goto {url}")
        t0, now_url = time.time(), before
        while time.time() - t0 < args.timeout:
            core.check_paused()
            time.sleep(0.25)
            now_url = current_url(st.read_elements(c, core.resolve_target(c), ocr="never", args=args)[0])
            if now_url and now_url != before:
                break
        import sc_images
        ms, settled = sc_images.wait_stable(c, core.resolve_target(c), 4000)
        t2 = core.resolve_target(c)
        print(f"opened: {now_url or url}" + (" (page still changing)" if not settled else ""))
        if t2["kind"] == "window":
            print(f"title: {t2.get('title', '')}")
    return Plan(T(f"Open the address {url} (Ctrl+L, type the address, Enter): {core.target_name(tgt)}.",
                  f"Открыть адрес {url} (Ctrl+L, ввод адреса, Enter): {core.target_name(tgt)}."), run,
                label=f"goto {url[:60]}")


# ---------------------------------------------------------------- bringing an element into view

def _well_inside(el, view):
    m = view["h"] * 0.1
    return view["y"] + m <= el["y"] and el["y"] + el["h"] <= view["y"] + view["h"] - m


def _jump(el):
    mod = sp.backend()
    return bool(mod and hasattr(mod, "scroll_into_view") and mod.scroll_into_view(el))


def reveal_to(c, t, query, role=None, nth=None, args=None):
    """Scroll the page with the wheel until `query` is in its middle part (or as close as the page
    allows: at the very top/bottom it stops moving). Returns the element."""
    prev_cy, edge, jumped = None, False, False
    for _ in range(REVEAL_STEPS):
        core.check_paused()
        els, _ = st.read_elements(c, t, ocr="never", offscreen=True, args=args)
        view = _page_rect(t, [e for e in els if sp.visible_in(e, t)] or els)
        ms = sp.match(els, query, role, nth)
        if not ms:
            raise st.NotMet(f"«{query}» is not on this page (also not below/above); `page --grep` to look")
        # of equal copies the one nearest the view: a hidden menu item far above is not where to go
        el = ms[0] if nth else min((m for m in ms if m["score"] == ms[0]["score"]),
                                   key=lambda m: sp.offscreen_distance(m, view))
        cy = el["y"] + el["h"] / 2
        aim = view["y"] + view["h"] * 0.4
        jumped_ok = jumped and _well_inside(el, view)  # after a jump anywhere clearly on screen is enough
        if sp.visible_in(el, view) and (abs(cy - aim) < view["h"] * 0.35 or jumped_ok):
            return el
        if not jumped and abs(cy - aim) > view["h"] * JUMP_SCREENS and _jump(el):
            jumped, prev_cy = True, None  # screens away: one jump through accessibility, not dozens of wheel clicks
            t = core.resolve_target(c)
            _settle(c, t, query, role, nth, cy, args)
            continue
        if prev_cy is not None and abs(cy - prev_cy) < 2:  # the wheel no longer moves it
            on_screen = sp.match(st.read_elements(c, t, ocr="never", args=args)[0], query, role, nth)
            if on_screen:  # the page end: the accessibility tree itself says it is on screen now
                return on_screen[0]
            if edge:
                raise st.NotMet(f"«{query}» does not come into view by scrolling the page (an inner scroll "
                                "area?); try `scroll … --at X Y` over that area")
            edge = True  # a short inner panel: try once more nearer its edge
        prev_cy = cy
        dy = cy - aim
        ticks = max(1, min(MAX_TICKS, round(abs(dy) / WHEEL_PX)))
        # the wheel goes over the element's own column: a chat list or side panel scrolls on its own,
        # and the middle of the page would scroll something else
        px = int(min(max(el["x"] + el["w"] / 2, view["x"] + 10), view["x"] + view["w"] - 10))
        py = view["y"] + int(view["h"] * ((0.85 if dy > 0 else 0.15) if edge else 0.5))
        core.check_point_owner(c, px, py)
        if (px, py) != tuple(c.be.pointer()):
            core.glide(c, px, py)
        c.be.wheel("down" if dy > 0 else "up", ticks, delay=0.05 / c.cfg.get("scroll_speed", 1.0),
                   check=core.make_check(c))
        t = core.resolve_target(c)
        _settle(c, t, query, role, nth, cy, args)
    raise st.NotMet(f"could not scroll «{query}» into view (a fixed panel or an inner scroll area?); "
                    "try `scroll … --at X Y` over that area")


def _settle(c, t, query, role, nth, before, args):
    """Browsers scroll smoothly: wait until the element stops moving (or SETTLE_S passes)."""
    deadline, last = time.time() + SETTLE_S, before
    while time.time() < deadline:
        time.sleep(SETTLE_POLL_S)
        core.check_paused()
        ms = sp.match(st.read_elements(c, t, ocr="never", offscreen=True, args=args)[0], query, role, nth)
        if not ms:
            return
        cy = ms[0]["y"] + ms[0]["h"] / 2
        if abs(cy - last) < 2 and abs(cy - before) >= 2:  # moved, and has come to rest
            return
        last = cy


def plan_reveal(c, args):
    if not args.text_q:
        raise Fail("reveal needs --text 'label'")
    tgt = core.resolve_target(c)

    def run():
        t = st.front(c, args)
        el = reveal_to(c, t, args.text_q, args.role, args.nth, args)
        to_shot = st.ensure_coords(c, core.resolve_target(c))
        c.save()
        print("in view: " + sp.format_line(1, el, to_shot))
    return Plan(T(f"Scroll the page to \"{args.text_q}\": {core.target_name(tgt)}.",
                  f"Прокрутить страницу до «{args.text_q}»: {core.target_name(tgt)}."), run,
                label=f"reveal «{args.text_q}»")
