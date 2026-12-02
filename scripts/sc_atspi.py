"""Linux accessibility (AT-SPI) with the same API as sc_uia_win. Best effort, optional.

Needs python3-gi and gir1.2-atspi-2.0 (Debian/Ubuntu). Chrome/Chromium expose their page
only with --force-renderer-accessibility (or when an assistive technology is running);
GTK, Qt (QT_ACCESSIBILITY=1) and Firefox work out of the box. When AT-SPI is missing,
available() is False and screenctl falls back to OCR / screenshots.

`hwnd` here is the X11 window id; the AT-SPI frame is found by the window's PID and geometry.
"""

import sys
import time

_Atspi = None


def _mod():
    global _Atspi
    if _Atspi is None:
        try:
            import gi
            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi
            _Atspi = Atspi
        except Exception:
            _Atspi = False
    return _Atspi or None


def available():
    if not sys.platform.startswith(("linux", "freebsd", "openbsd")):
        return False
    a = _mod()
    if not a:
        return False
    try:
        return a.get_desktop(0) is not None
    except Exception:
        return False


ROLE_MAP = {"push button": "button", "toggle button": "button", "entry": "edit", "password text": "edit",
            "text": "edit", "link": "link", "label": "text", "static": "text", "paragraph": "text",
            "heading": "text", "list item": "listitem", "menu item": "menuitem", "check box": "checkbox",
            "check menu item": "menuitem", "radio button": "radiobutton", "radio menu item": "menuitem",
            "combo box": "combobox", "page tab": "tabitem", "document web": "document", "document frame": "document",
            "image": "image", "table cell": "dataitem", "tree item": "treeitem", "spin button": "spinner",
            "slider": "slider", "frame": "window", "panel": "pane", "section": "group", "filler": "pane"}
NOISE_IF_UNNAMED = {"pane", "group", "text", "image", "window", "scroll pane", "list", "table", "tool bar",
                    "menu bar", "page tab list", "status bar", "separator", "scroll bar"}


_BE = None


def _x11_info(xid):
    """(pid, x, y, w, h) of an X11 window, through screenctl's own backend."""
    global _BE
    try:
        if _BE is None:  # one X connection per process: `wait` polls this several times a second
            import sc_x11
            _BE = sc_x11.Backend()
        d = _BE.describe(xid)
        pid = _BE.process_ident(xid)[0]  # without the pid two maximized apps look identical
        return pid, d["x"], d["y"], d["w"], d["h"]
    except Exception:
        return None, None, None, None, None


def _states(a, acc):
    try:
        st = acc.get_state_set()
        return {name: st.contains(getattr(a.StateType, name)) for name in
                ("SHOWING", "VISIBLE", "ENABLED", "SENSITIVE", "FOCUSED")}
    except Exception:
        return {}


# Firefox (and Chromium for some nodes) keeps the text of a <div>/<p>/<li> in the element's Text
# interface, not in its name: without this, chat messages and custom menus were invisible to `see`.
OWN_TEXT_ROLES = {"section", "paragraph", "label", "static", "heading", "list item", "table cell", "menu item",
                  "push button", "link", "block quote", "article", "caption", "generic", "description value",
                  "landmark"}
EMBEDDED = "\ufffc"  # a child element's place inside the parent's text: the child is read on its own
OWN_TEXT_MAX = 300


def _own_text(a, acc):
    try:
        txt = acc.get_text_iface() if hasattr(acc, "get_text_iface") else None
        if txt is None:
            return ""
        # Firefox answers "" when asked for more characters than there are: ask for the exact count
        n = min(a.Text.get_character_count(txt), OWN_TEXT_MAX)
        raw = a.Text.get_text(txt, 0, n) if n > 0 else ""
    except Exception:
        return ""
    text = " ".join((raw or "").replace(EMBEDDED, " ").split())
    if text:  # Chromium gives a <div> the text of its <span> too: the child reports it, not both
        try:
            for i in range(min(acc.get_child_count(), 10)):
                ch = acc.get_child_at_index(i)
                if ch is not None and " ".join((ch.get_name() or "").split()) == text:
                    return ""
        except Exception:
            pass
    return text


def _read(a, acc):
    try:
        role = acc.get_role_name() or ""
        ext = acc.get_extents(a.CoordType.SCREEN)
        name = " ".join((acc.get_name() or "").split())
    except Exception:
        return None
    st = _states(a, acc)
    password = role == "password text"
    if not name and role in OWN_TEXT_ROLES:
        name = _own_text(a, acc)
    value = None
    if not password:
        try:
            txt = acc.get_text_iface() if hasattr(acc, "get_text_iface") else None
            if txt is not None and role in ("entry", "text", "combo box"):
                value = a.Text.get_text(txt, 0, -1) or None
        except Exception:
            value = None
    return {"name": name, "role": ROLE_MAP.get(role, role.replace(" ", "")),
            "x": ext.x, "y": ext.y, "w": ext.width, "h": ext.height,
            "enabled": st.get("ENABLED", True) and st.get("SENSITIVE", True), "focused": st.get("FOCUSED", False),
            "value": value, "password": password, "aid": "", "_raw_role": role,
            "_showing": st.get("SHOWING", True) and st.get("VISIBLE", True)}


def _frame_for(a, xid):
    pid, x, y, w, h = _x11_info(xid)
    desk = a.get_desktop(0)
    best, best_d = None, None
    for i in range(desk.get_child_count()):
        app = desk.get_child_at_index(i)
        if app is None:
            continue
        try:
            if pid and app.get_process_id() != pid:
                continue
        except Exception:
            continue
        for j in range(app.get_child_count()):
            fr = app.get_child_at_index(j)
            if fr is None:
                continue
            try:
                e = fr.get_extents(a.CoordType.SCREEN)
            except Exception:
                continue
            d = abs(e.x - (x or 0)) + abs(e.y - (y or 0)) + abs(e.width - (w or 0)) + abs(e.height - (h or 0))
            if best is None or d < best_d:
                best, best_d = fr, d
    return best


_LAST = {}  # (name, x, y, w, h) -> accessible, from the latest elements() call: scroll_into_view uses it


def _key(d):
    return (d.get("name"), d.get("x"), d.get("y"), d.get("w"), d.get("h"))


def elements(hwnd, timeout_s=1.5, include_offscreen=False, max_items=2000):
    a = _mod()
    if not a:
        raise OSError("AT-SPI is not available")
    frame = _frame_for(a, hwnd)
    if frame is None:
        return []
    out, stack, deadline = [], [frame], time.time() + max(1.0, timeout_s * 3)
    _LAST.clear()
    while stack and len(out) < max_items and time.time() < deadline:
        acc = stack.pop()
        d = _read(a, acc)
        if d is None:
            continue
        if not include_offscreen and not d["_showing"]:
            continue  # hidden subtrees are skipped whole
        if d["w"] > 0 and d["h"] > 0 and (d["name"] or d["value"] or d["_raw_role"] not in NOISE_IF_UNNAMED):
            out.append({k: v for k, v in d.items() if not k.startswith("_")})
            _LAST[_key(d)] = acc
        try:
            n = acc.get_child_count()
        except Exception:
            n = 0
        for i in reversed(range(min(n, 500))):
            try:
                ch = acc.get_child_at_index(i)
            except Exception:
                ch = None
            if ch is not None:
                stack.append(ch)
    return out


def element_at(x, y):
    a = _mod()
    if not a:
        return None
    desk = a.get_desktop(0)
    for i in range(desk.get_child_count()):
        app = desk.get_child_at_index(i)
        if app is None:
            continue
        for j in range(app.get_child_count()):
            fr = app.get_child_at_index(j)
            try:
                comp = fr.get_component_iface()
                acc = comp.get_accessible_at_point(int(x), int(y), a.CoordType.SCREEN) if comp else None
            except Exception:
                acc = None
            if acc is not None:
                d = _read(a, acc)
                if d:
                    out = {k: v for k, v in d.items() if not k.startswith("_")}
                    try:
                        out["pid"] = app.get_process_id()
                    except Exception:
                        out["pid"] = 0
                    out["hwnd"] = 0  # AT-SPI does not know X11 ids
                    return out
    return None


def focused():
    return None  # AT-SPI has no cheap global "focused element" query; screenctl checks the window instead


TAB_ACTIONS = ("switch", "activate", "click", "press")  # Firefox names it "switch"; take the first one offered
PAGE_ROLES = {"document web", "document frame", "internal frame", "embedded"}


def _tab_accs(a, hwnd):
    """Page-tab accessibles of a window's tab strip, the scrolled-away ones too; page content is skipped."""
    frame = _frame_for(a, hwnd)
    out, stack, seen = [], [frame] if frame is not None else [], 0
    while stack and seen < 3000:
        acc = stack.pop()
        seen += 1
        try:
            role = acc.get_role_name() or ""
        except Exception:
            continue
        if role == "page tab":
            out.append(acc)
            continue
        if role in PAGE_ROLES:
            continue
        try:
            n = min(acc.get_child_count(), 500)
        except Exception:
            n = 0
        for i in reversed(range(n)):
            try:
                ch = acc.get_child_at_index(i)
            except Exception:
                ch = None
            if ch is not None:
                stack.append(ch)
    return out


def tabs(hwnd):
    """[{name, selected}] of the window's browser tabs in strip order; [] when it has none."""
    a = _mod()
    if not a:
        return []
    out = []
    for acc in _tab_accs(a, hwnd):
        try:
            out.append({"name": " ".join((acc.get_name() or "").split()),
                        "selected": acc.get_state_set().contains(a.StateType.SELECTED)})
        except Exception:
            continue
    return out


def switch_tab(hwnd, index):
    """Bring the index-th tab (as listed by tabs()) to the front through its own action: no pointer, so a tab
    scrolled out of the strip or covered by its arrows is reached too. True if the action was accepted."""
    a = _mod()
    accs = _tab_accs(a, hwnd) if a else []
    if not 0 <= index < len(accs):
        return False
    try:
        act = accs[index].get_action_iface()
        names = [act.get_action_name(i) for i in range(act.get_n_actions())] if act else []
    except Exception:
        return False
    pick = next((names.index(n) for n in TAB_ACTIONS if n in names), 0 if names else None)
    if pick is None:
        return False
    try:
        return bool(act.do_action(pick))
    except Exception:
        return False


def scroll_into_view(el):
    """Ask the application to scroll the element into view, as a page does for "find": one jump instead
    of dozens of wheel clicks for something screens away. False when it cannot (then the wheel does it)."""
    a = _mod()
    acc = _LAST.get(_key(el)) if a else None
    if acc is None:
        return False
    try:
        comp = acc.get_component_iface()
        return bool(comp and comp.scroll_to(a.ScrollType.ANYWHERE))
    except Exception:
        return False
