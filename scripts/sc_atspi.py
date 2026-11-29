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


def _read(a, acc):
    try:
        role = acc.get_role_name() or ""
        ext = acc.get_extents(a.CoordType.SCREEN)
        name = " ".join((acc.get_name() or "").split())
    except Exception:
        return None
    st = _states(a, acc)
    password = role == "password text"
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


def elements(hwnd, timeout_s=1.5, include_offscreen=False, max_items=2000):
    a = _mod()
    if not a:
        raise OSError("AT-SPI is not available")
    frame = _frame_for(a, hwnd)
    if frame is None:
        return []
    out, stack, deadline = [], [frame], time.time() + max(1.0, timeout_s * 3)
    while stack and len(out) < max_items and time.time() < deadline:
        acc = stack.pop()
        d = _read(a, acc)
        if d is None:
            continue
        if not include_offscreen and not d["_showing"]:
            continue  # hidden subtrees are skipped whole
        if d["w"] > 0 and d["h"] > 0 and (d["name"] or d["value"] or d["_raw_role"] not in NOISE_IF_UNNAMED):
            out.append({k: v for k, v in d.items() if not k.startswith("_")})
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
