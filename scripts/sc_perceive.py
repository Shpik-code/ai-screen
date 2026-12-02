"""Seeing a window as text: matching, formatting and small image helpers.

Platform-neutral, pure logic (the platform part is sc_uia_win / sc_atspi, OCR is sc_ocr).
Element dicts: name, role, x, y, w, h (root/screen px), enabled, focused, value, password, aid.
"""

import re
import sys
import unicodedata

INTERACTIVE = {"button", "splitbutton", "link", "hyperlink", "menuitem", "listitem", "tabitem", "checkbox",
               "radiobutton", "radio", "combobox", "edit", "treeitem", "dataitem", "headeritem", "slider",
               "spinner"}
ROLE_ALIASES = {"hyperlink": "link", "radio": "radiobutton", "textbox": "edit", "input": "edit",
                "field": "edit", "tab": "tabitem", "item": "listitem", "menu": "menuitem", "check": "checkbox",
                "dropdown": "combobox", "select": "combobox"}

OCCLUDERS = ("button", "link", "menuitem", "tabitem", "checkbox", "radiobutton", "combobox", "edit", "slider",
             "spinner")  # controls a click would press instead of the target under them
CLICK_GRID = 12  # candidate columns across a covered element

TIER_EXACT, TIER_PREFIX, TIER_WORD, TIER_CONTAINS = 100, 80, 60, 40
VALUE_FACTOR, AID_FACTOR = 0.5, 0.4  # a hit on the value / automation id ranks below a hit on the name
BONUS_INTERACTIVE, PENALTY_DISABLED = 8, 15
NAME_MAX = 80
VALUE_MAX = 40


def backend():
    """The accessibility module for this platform, or None when there is none."""
    try:
        if sys.platform == "win32":
            import sc_uia_win as mod
        elif sys.platform.startswith(("linux", "freebsd", "openbsd")):
            import sc_atspi as mod
        else:
            return None
    except ImportError:
        return None
    try:
        return mod if mod.available() else None
    except Exception:
        return None


# ---------------------------------------------------------------- matching

def norm(s):
    """Case-, ё- and whitespace-insensitive form of a label."""
    s = unicodedata.normalize("NFKC", str(s or ""))
    s = s.replace(" ", " ").replace("​", "").replace("­", "")
    s = s.casefold().replace("ё", "е")
    return " ".join(s.split())


def _tier(hay, q):
    if not hay or not q:
        return 0
    if hay == q:
        return TIER_EXACT
    if hay.startswith(q):
        return TIER_PREFIX
    if re.search(r"(?<!\w)" + re.escape(q) + r"(?!\w)", hay):
        return TIER_WORD
    if q in hay:
        return TIER_CONTAINS
    return 0


def _role_ok(el_role, want):
    if not want:
        return True
    want = norm(want)
    want = ROLE_ALIASES.get(want, want)
    have = norm(el_role)
    have = ROLE_ALIASES.get(have, have)
    return have == want or (want == "button" and have == "splitbutton")


def score(el, query):
    q = norm(query)
    s = max(_tier(norm(el.get("name")), q),
            VALUE_FACTOR * _tier(norm(el.get("value")), q),
            AID_FACTOR * _tier(norm(el.get("aid")), q))
    if not s:
        return 0
    if el.get("role") in INTERACTIVE:
        s += BONUS_INTERACTIVE
    if not el.get("enabled", True):
        s -= PENALTY_DISABLED
    return s


def match(elements, query, role=None, nth=None):
    """Elements whose name (then value, then automation id) matches `query`, best first.

    Same score: reading order (top to bottom, left to right). `nth` (1-based) picks one
    among the equally best; past their count it counts in the whole list. Returns a list
    (empty when nothing matches); each item is a copy with "score" added.
    """
    found = []
    for el in elements:
        if not _role_ok(el.get("role", ""), role):
            continue
        s = score(el, query)
        if s > 0:
            found.append(dict(el, score=s))
    found.sort(key=lambda e: (-e["score"], e.get("y", 0), e.get("x", 0)))
    if nth is None:
        return found
    if nth < 1:
        return []
    best = [e for e in found if found and e["score"] == found[0]["score"]]
    pool = best if nth <= len(best) else found
    return [pool[nth - 1]] if nth <= len(pool) else []


# ---------------------------------------------------------------- output

def _clip(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def center(el):
    return el["x"] + el["w"] / 2, el["y"] + el["h"] / 2


def format_line(i, el, to_shot, full=False):
    """`12 button "Sign in" 640,410 120x32 [disabled] [focused] ="value"` (centre and size in shot px).
    full: names and values uncut (a link's whole address)."""
    cx, cy = to_shot(center(el))
    x0, y0 = to_shot((el["x"], el["y"]))
    x1, y1 = to_shot((el["x"] + el["w"], el["y"] + el["h"]))
    name = el.get("name") or ""
    label = _quote(" ".join(name.split()) if full else _clip(name, NAME_MAX)) if name else ("#" + _clip(el["aid"], 40) if el.get("aid") else '""')
    parts = [str(i), el.get("role") or "?", label, f"{round(cx)},{round(cy)}",
             f"{max(1, round(x1 - x0))}x{max(1, round(y1 - y0))}"]
    if not el.get("enabled", True):
        parts.append("[disabled]")
    if el.get("focused"):
        parts.append("[focused]")
    if el.get("password"):
        parts.append("[password]")
    val = el.get("value")
    if val and not el.get("password") and norm(val) != norm(name):
        parts.append("=" + _quote(" ".join(str(val).split()) if full else _clip(val, VALUE_MAX)))
    return " ".join(parts)


def page_of(items, offset, limit):
    """(the items to print, a footer or None): `see`/`page` print long lists in pages, and say how to go on."""
    offset = max(0, offset or 0)
    shown = items[offset:offset + limit]
    rest = len(items) - offset - len(shown)
    if offset >= len(items) and items:
        return [], f"… --offset {offset} is past the end: there are {len(items)} items"
    if rest > 0:
        return shown, (f"… shown {offset + 1}-{offset + len(shown)} of {len(items)}; {rest} more: add "
                       f"--offset {offset + len(shown)} for the next page, or narrow with --filter/--grep/--role")
    if offset:
        return shown, f"… shown {offset + 1}-{offset + len(shown)} of {len(items)} (the end)"
    return shown, None


def _inside(p, r):
    return r["x"] <= p[0] < r["x"] + r["w"] and r["y"] <= p[1] < r["y"] + r["h"]


def _contains(outer, inner):
    return (outer["x"] <= inner["x"] and outer["y"] <= inner["y"]
            and outer["x"] + outer["w"] >= inner["x"] + inner["w"] and outer["y"] + outer["h"] >= inner["y"] + inner["h"])


def covers(el, elements):
    """Other controls lying over the element: a tab-strip scroll arrow over a half-hidden tab, the tab's
    own close button. A click there would press them, so click_point steers around them. Elements that
    contain the target are its ancestors (or Chromium's duplicate of it), not covers."""
    out = []
    for o in elements:
        if o is el or not any(_role_ok(o.get("role", ""), r) for r in OCCLUDERS) or _contains(o, el):
            continue
        if (o["x"] < el["x"] + el["w"] and el["x"] < o["x"] + o["w"]
                and o["y"] < el["y"] + el["h"] and el["y"] < o["y"] + o["h"]):
            out.append({k: o[k] for k in ("x", "y", "w", "h")})
    return out


def click_point(el, rect):
    """A point on the part of the element a click really reaches: inside rect (a menu or row that runs
    past the window edge) and off the controls in el["covers"]; of those, the one nearest the centre."""
    x0, y0 = max(el["x"], rect["x"]), max(el["y"], rect["y"])
    x1, y1 = min(el["x"] + el["w"], rect["x"] + rect["w"]), min(el["y"] + el["h"], rect["y"] + rect["h"])
    if x1 - x0 < 2 or y1 - y0 < 2:
        return center(el)
    mid = ((x0 + x1) / 2, (y0 + y1) / 2)
    cov = el.get("covers") or ()
    if not any(_inside(mid, r) for r in cov):
        return mid
    pts = [(x0 + (x1 - x0) * (i + .5) / CLICK_GRID, y0 + (y1 - y0) * (j + .5) / 3)
           for i in range(CLICK_GRID) for j in range(3)]
    free = [p for p in pts if not any(_inside(p, r) for r in cov)]
    if not free:
        return mid
    return min(free, key=lambda p: (p[0] - mid[0]) ** 2 + (p[1] - mid[1]) ** 2)


def visible_in(el, rect):
    """Is (the visible part of) the element inside rect (x, y, w, h in the same px as the element)?"""
    cx, cy = click_point(el, rect)
    return rect["x"] <= cx < rect["x"] + rect["w"] and rect["y"] <= cy < rect["y"] + rect["h"]


def _approx(n):
    return int(round(n / 10.0) * 10) or int(round(n))


def offscreen_distance(el, rect):
    """How far (px) an element lies outside rect; 0 when inside."""
    cx, cy = center(el)
    dx = max(rect["x"] - cx, 0, cx - (rect["x"] + rect["w"]))
    dy = max(rect["y"] - cy, 0, cy - (rect["y"] + rect["h"]))
    return dx + dy


def offscreen_hint(el, rect):
    """Where an element outside the visible rect is, so the agent can scroll to it; None if visible."""
    if visible_in(el, rect):
        return None
    cx, cy = center(el)
    bottom, right = rect["y"] + rect["h"], rect["x"] + rect["w"]
    if cy >= bottom:
        return f"below the visible area by ~{_approx(cy - bottom)} px"
    if cy < rect["y"]:
        return f"above the visible area by ~{_approx(rect['y'] - cy)} px"
    if cx >= right:
        return f"right of the visible area by ~{_approx(cx - right)} px"
    return f"left of the visible area by ~{_approx(rect['x'] - cx)} px"


def ocr_elements(img_lines, origin_x, origin_y, scale):
    """OCR boxes on a shot image (image px at `scale` image px per root px) -> root-px elements."""
    scale = scale or 1.0
    out = []
    for ln in img_lines:
        text = " ".join(str(ln.get("text", "")).split())
        if not text:
            continue
        out.append({"name": text, "role": "text(ocr)",
                    "x": round(origin_x + ln["x"] / scale), "y": round(origin_y + ln["y"] / scale),
                    "w": max(1, round(ln["w"] / scale)), "h": max(1, round(ln["h"] / scale)),
                    "enabled": True, "focused": False, "value": None, "password": False, "aid": "",
                    "kind": ln.get("kind", "line")})
    return out


# ---------------------------------------------------------------- "did the screen change?"

DIFF_TOLERANCE = 24  # per-channel difference that still counts as "the same" (JPEG noise, subpixel AA)


def _diff_mask(a, b, tol):
    from PIL import ImageChops
    if a.size != b.size:
        raise ValueError(f"images differ in size: {a.size} vs {b.size}")
    d = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L")
    return d.point(lambda v: 255 if v > tol else 0)


def diff_ratio(a, b, tol=DIFF_TOLERANCE):
    """Fraction (0..1) of pixels that differ between two same-size images."""
    mask = _diff_mask(a, b, tol)
    changed = mask.histogram()[255]
    return changed / float(mask.width * mask.height or 1)


def changed_bbox(a, b, tol=DIFF_TOLERANCE):
    """(x, y, w, h) of the area that changed between two same-size images, or None."""
    box = _diff_mask(a, b, tol).getbbox()
    if not box:
        return None
    return box[0], box[1], box[2] - box[0], box[3] - box[1]
