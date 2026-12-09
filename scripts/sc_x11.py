"""X11 backend for screenctl: python-xlib + XTEST for input, Pillow for capture."""

import select
import time

from Xlib import X, XK, display
from Xlib.ext import xtest

from sc_common import Fail


BUTTON_CODES = {"left": 1, "middle": 2, "right": 3}
WHEEL_CODES = {"up": 4, "down": 5, "left": 6, "right": 7}
PASTE_SETTLE_S = 0.25  # the app reads the clipboard after Ctrl+V


def char_keysym(ch):
    if ch == "\n":
        return XK.XK_Return
    if ch == "\t":
        return XK.XK_Tab
    o = ord(ch)
    if 0x20 <= o <= 0x7E or 0xA0 <= o <= 0xFF:
        return o
    return 0x01000000 | o  # Unicode keysym


class Keyboard:
    """Presses arbitrary keysyms via spare keycodes bound for a moment.

    Text always goes through spare keycodes bound to the exact keysym on every
    level and group, so the result does not depend on the active layout (us/ru),
    Shift or Caps Lock.
    """

    def __init__(self, d):
        self.d = d
        lo, hi = d.display.info.min_keycode, d.display.info.max_keycode
        mapping = d.get_keyboard_mapping(lo, hi - lo + 1)
        self.per = len(mapping[0])
        self.spares = [lo + i for i, syms in enumerate(mapping) if not any(syms)]
        self.spares.reverse()  # high keycodes are least likely to mean anything to anyone
        self.bound = set()
        if not self.spares:
            raise Fail("no spare keycodes to type unmapped characters")

    def restore(self):
        for kc in self.bound:
            self.d.change_keyboard_mapping(kc, [[0] * self.per])
        self.bound.clear()
        self.d.sync()

    def bind_batch(self, keysyms):
        result = {}
        for kc, ks in zip(self.spares, keysyms):
            self.d.change_keyboard_mapping(kc, [[ks] * self.per])
            self.bound.add(kc)
            result[ks] = kc
        self.d.sync()
        time.sleep(0.08)  # clients must process MappingNotify before the key events arrive
        return result

    def tap(self, kc, delay):
        xtest.fake_input(self.d, X.KeyPress, kc)
        self.d.sync()
        time.sleep(0.004)
        xtest.fake_input(self.d, X.KeyRelease, kc)
        self.d.sync()
        time.sleep(delay)

    def code_for(self, keysym):
        kc = self.d.keysym_to_keycode(keysym)
        return kc if kc else self.bind_batch([keysym])[keysym]


class Backend:
    name = "x11"

    def __init__(self):
        self.d = display.Display()
        self.root = self.d.screen().root
        g = self.root.get_geometry()
        self.sw, self.sh = g.width, g.height
        if not self.d.has_extension("XTEST"):
            raise Fail("X server has no XTEST extension")

    # ---- helpers
    def _atom(self, name):
        return self.d.intern_atom(name)

    def _prop(self, win, name, typ=X.AnyPropertyType):
        try:
            p = win.get_full_property(self._atom(name), typ)
        except Exception:
            return None
        return p.value if p else None

    def _win(self, wid):
        return self.d.create_resource_object("window", wid)

    # ---- geometry
    def screen_rect(self):
        return 0, 0, self.sw, self.sh

    def monitors(self):
        out = []
        try:
            r = self.root.xrandr_get_monitors(is_active=True)
            for i, m in enumerate(r.monitors):
                out.append({"index": i, "name": self.d.get_atom_name(m.name), "primary": bool(m.primary),
                            "x": m.x, "y": m.y, "w": m.width_in_pixels, "h": m.height_in_pixels})
        except Exception:
            pass
        return out or [{"index": 0, "name": "screen", "primary": True, "x": 0, "y": 0, "w": self.sw, "h": self.sh}]

    def grab(self, bbox):
        from PIL import ImageGrab  # lazy: commands without images do not pay for Pillow
        return ImageGrab.grab(bbox=bbox, xdisplay=None)

    # ---- windows
    def clients(self):
        """Managed top-level windows, topmost first."""
        v = self._prop(self.root, "_NET_CLIENT_LIST_STACKING") or self._prop(self.root, "_NET_CLIENT_LIST")
        return [int(w) for w in reversed(v or [])]

    def exists(self, wid):
        return wid in self.clients()

    def active(self):
        v = self._prop(self.root, "_NET_ACTIVE_WINDOW")
        return int(v[0]) if v is not None and len(v) else 0

    def describe(self, wid):
        w = self._win(wid)
        title = self._prop(w, "_NET_WM_NAME", self._atom("UTF8_STRING"))
        if title is None:
            title = self._prop(w, "WM_NAME")
        if isinstance(title, bytes):
            title = title.decode("utf-8", "replace")
        try:
            cls = w.get_wm_class()
            cls = cls[1] if cls else ""
        except Exception:
            cls = ""
        state = []
        for a in self._prop(w, "_NET_WM_STATE") or []:
            try:
                s = self.d.get_atom_name(a).replace("_NET_WM_STATE_", "").lower()
                state.append("maximized" if s == "maximized_vert" else s)
            except Exception:
                pass
        g = w.get_geometry()
        t = w.translate_coords(self.root, 0, 0)
        return {"title": title or "", "class": cls, "state": state,
                "x": -t.x, "y": -t.y, "w": g.width, "h": g.height}

    def activate(self, wid):
        from Xlib.protocol import event
        # source indication 2 = pager, so focus-stealing prevention lets it through
        ev = event.ClientMessage(window=self._win(wid), client_type=self._atom("_NET_ACTIVE_WINDOW"),
                                 data=(32, [2, X.CurrentTime, 0, 0, 0]))
        self.root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        self.d.flush()
        for _ in range(20):
            time.sleep(0.05)
            if self.active() == wid:
                break
        time.sleep(0.15)  # let it repaint before anyone looks at it
        return self.active() == wid

    # ---- who owns a window / a point (input goes only into the target)
    def _pid(self, wid):
        v = self._prop(self._win(wid), "_NET_WM_PID") if wid else None
        return int(v[0]) if v is not None and len(v) else None

    def process_ident(self, wid):
        """(pid, start time) of the program that owns the window: a window id alone can be reused."""
        pid = self._pid(wid)
        start = None
        if pid:
            try:
                with open(f"/proc/{pid}/stat") as f:
                    start = int(f.read().rsplit(")", 1)[1].split()[19])
            except (OSError, ValueError, IndexError):
                start = None
        return pid, start

    def window_info(self, wid):
        if not wid:
            return None
        try:
            d = self.describe(wid)
        except Exception:
            return None
        tr = self._prop(self._win(wid), "WM_TRANSIENT_FOR")
        return {"hwnd": wid, "owner": int(tr[0]) if tr is not None and len(tr) else wid,
                "pid": self._pid(wid), "title": d["title"], "class": d["class"], "app": True}

    def window_at(self, x, y):
        child = self.root.translate_coords(self.root, int(x), int(y)).child
        cid = child.id if hasattr(child, "id") else int(child or 0)
        if not cid:
            return None
        wid = self.find_client(cid)
        if not wid:
            # an override-redirect popup (menu, dropdown, tooltip): no WM client to tell its owner;
            # it is the window under the pointer, opened by whatever has the focus
            return {"hwnd": cid, "owner": self.active(), "pid": None, "title": "", "class": "", "app": False}
        return self.window_info(wid)

    def foreground_info(self):
        return self.window_info(self.active())

    def belongs_to(self, info, target):
        if not info:
            return False
        if target in (info["hwnd"], info["owner"]):
            return True
        pid = self._pid(target)
        return bool(pid) and info.get("pid") == pid and not info.get("app")

    def find_client(self, wid):
        """Map a frame/child window id (what a click hits) to the managed client window."""
        clients = set(self.clients())
        todo, seen = [wid], set()
        while todo:
            cur = todo.pop(0)
            if cur in clients:
                return cur
            if cur in seen or not cur:
                continue
            seen.add(cur)
            try:
                todo.extend(c.id for c in self._win(cur).query_tree().children)
            except Exception:
                pass
        return 0

    def pick(self, timeout):
        fnt = self.d.open_font("cursor")
        cur = fnt.create_glyph_cursor(fnt, 34, 35, (65535, 0, 0), (65535, 65535, 65535))  # crosshair
        if self.root.grab_pointer(False, X.ButtonPressMask, X.GrabModeAsync, X.GrabModeAsync,
                                  X.NONE, cur, X.CurrentTime) != X.GrabSuccess:
            raise Fail("could not grab the pointer (another app holds it)")
        self.root.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
        picked = None
        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                if not self.d.pending_events():
                    select.select([self.d.fileno()], [], [], 0.2)
                    continue
                ev = self.d.next_event()
                if ev.type == X.ButtonPress:
                    if ev.detail == 1:
                        picked = int(ev.child) if ev.child else 0
                    break
                if ev.type == X.KeyPress and self.d.keycode_to_keysym(ev.detail, 0) == XK.XK_Escape:
                    break
        finally:
            self.d.ungrab_pointer(X.CurrentTime)
            self.d.ungrab_keyboard(X.CurrentTime)
            self.d.flush()
        if picked is None:
            raise Fail("selection cancelled or timed out")
        wid = self.find_client(picked) if picked else 0
        if not wid:
            raise Fail("clicked on the desktop, not a window")
        return wid

    # ---- pointer
    def pointer(self):
        p = self.root.query_pointer()
        return p.root_x, p.root_y

    def move(self, x, y, duration=0.0):
        if duration > 0:
            sx, sy = self.pointer()
            steps = max(2, int(duration / 0.01))
            for i in range(1, steps + 1):
                xtest.fake_input(self.d, X.MotionNotify, x=round(sx + (x - sx) * i / steps),
                                 y=round(sy + (y - sy) * i / steps))
                self.d.sync()
                time.sleep(duration / steps)
        xtest.fake_input(self.d, X.MotionNotify, x=x, y=y)
        self.d.sync()

    def button(self, name, down=True, up=True):
        b = BUTTON_CODES[name]
        if down:
            xtest.fake_input(self.d, X.ButtonPress, b)
            self.d.sync()
        if down and up:
            time.sleep(0.03)
        if up:
            xtest.fake_input(self.d, X.ButtonRelease, b)
            self.d.sync()

    def wheel(self, direction, amount, delay=0.07, check=None):
        b = WHEEL_CODES[direction]
        for i in range(amount):
            if check:
                check(i)
            xtest.fake_input(self.d, X.ButtonPress, b)
            self.d.sync()
            xtest.fake_input(self.d, X.ButtonRelease, b)
            self.d.sync()
            time.sleep(delay)  # a visible scroll, not a jump

    # ---- keyboard
    def type_text(self, text, delay, check=None):
        kb = Keyboard(self.d)
        try:
            ks_list = [char_keysym(c) for c in text.replace("\r\n", "\n")]
            i = 0
            while i < len(ks_list):
                # a run of characters whose distinct keysyms fit into the spare keycodes
                distinct, j = [], i
                while j < len(ks_list):
                    if ks_list[j] not in distinct:
                        if len(distinct) >= len(kb.spares):
                            break
                        distinct.append(ks_list[j])
                    j += 1
                codes = kb.bind_batch(distinct)
                for k, ks in enumerate(ks_list[i:j], i):
                    if check:
                        check(k)
                    kb.tap(codes[ks], delay)
                time.sleep(0.08)  # do not rebind keys the app has not consumed yet
                i = j
        finally:
            kb.restore()

    def _keysym(self, name):
        if len(name) == 1:
            return char_keysym(name)
        ks = XK.string_to_keysym(name) or XK.string_to_keysym(name.capitalize()) or XK.string_to_keysym(name.upper())
        if not ks:
            raise Fail(f"unknown key name: {name}")
        return ks

    def paste_text(self, text):
        """Ctrl+V through the clipboard with xclip or xsel (owning the X selection needs a process that
        stays around); the clipboard's previous text is put back."""
        import shutil
        import subprocess
        if shutil.which("xclip"):
            get, put = ["xclip", "-selection", "clipboard", "-o"], ["xclip", "-selection", "clipboard", "-i"]
        elif shutil.which("xsel"):
            get, put = ["xsel", "--clipboard", "--output"], ["xsel", "--clipboard", "--input"]
        else:
            raise Fail("--paste on Linux needs xclip or xsel: sudo apt install xclip")
        old = subprocess.run(get, capture_output=True, timeout=5)
        subprocess.run(put, input=text.encode("utf-8"), timeout=5, check=True)
        try:
            self.press_combo(["Control_L", "v"])
            time.sleep(PASTE_SETTLE_S)
        finally:
            if old.returncode == 0:
                subprocess.run(put, input=old.stdout, timeout=5)

    def press_combo(self, names, repeat=1, check=None):
        kb = Keyboard(self.d)
        try:
            codes = [kb.code_for(self._keysym(n)) for n in names]
            for r in range(repeat):
                if check:
                    check(r)
                for kc in codes:
                    xtest.fake_input(self.d, X.KeyPress, kc)
                    self.d.sync()
                    time.sleep(0.01)
                for kc in reversed(codes):
                    xtest.fake_input(self.d, X.KeyRelease, kc)
                    self.d.sync()
                    time.sleep(0.01)
                time.sleep(0.03)
        finally:
            kb.restore()

    # ---- for the panel
    def window_image(self, wid):
        """The window's own pixels even when other windows cover it (needs a compositing WM)."""
        from PIL import Image
        if not self.d.has_extension("Composite"):
            return None
        from Xlib.ext import composite  # noqa: F401  (registers the window methods)
        client = self._win(wid)
        frame = client
        while True:  # the compositor redirects the frame, a direct child of root
            parent = frame.query_tree().parent
            if not parent or parent.id == self.root.id:
                break
            frame = parent
        try:
            g = frame.get_geometry()
            pm = frame.composite_name_window_pixmap()
            try:
                raw = pm.get_image(0, 0, g.width, g.height, X.ZPixmap, 0xFFFFFFFF)
            finally:
                pm.free()
        except Exception:
            return None  # unmapped (minimised) windows have no pixmap
        img = Image.frombytes("RGB", (g.width, g.height), raw.data, "raw", "BGRX")
        f = frame.translate_coords(self.root, 0, 0)
        c = self.describe(wid)
        ox, oy = c["x"] - (-f.x), c["y"] - (-f.y)  # client area inside the frame: drop decorations
        return img.crop((ox, oy, ox + c["w"], oy + c["h"]))

    def _top_frame(self, wid):
        frame = self._win(wid)
        while True:
            parent = frame.query_tree().parent
            if not parent or parent.id == self.root.id:
                return frame
            frame = parent

    def above(self, wid, rect):
        """The windows drawn over `rect` above the target, bottom to top, not counting the overlay's own
        (menus, tooltips and dialogs are pixels the agent must see). A string when that cannot be told."""
        from sc_common import OVERLAY_PROP
        frame = self._top_frame(wid)
        kids = list(self.root.query_tree().children)  # bottom to top
        ids = [k.id for k in kids]
        if frame.id not in ids:
            return "the target's frame is not a child of the root"
        x0, y0, x1, y1 = rect["x"], rect["y"], rect["x"] + rect["w"], rect["y"] + rect["h"]
        out = []
        for w in kids[ids.index(frame.id) + 1:]:
            try:
                a = w.get_attributes()
                if a.map_state != X.IsViewable or a.win_class == X.InputOnly:
                    continue
                if self._prop(w, OVERLAY_PROP) is not None:
                    continue
                g = w.get_geometry()
            except Exception as e:
                return f"could not inspect a window above ({type(e).__name__})"  # unsure: take the safe path
            if g.x < x1 and g.x + g.width > x0 and g.y < y1 and g.y + g.height > y0:
                if g.border_width:
                    return f"a window above 0x{w.id:x} has a border"
                out.append((w, g))
        return out

    def _layer(self, w, g):
        """What one window draws, as RGBA (a 32-bit window carries its own alpha); None when unreadable."""
        from PIL import Image
        try:
            pm = w.composite_name_window_pixmap()
            try:
                raw = pm.get_image(0, 0, g.width, g.height, X.ZPixmap, 0xFFFFFFFF)
            finally:
                pm.free()
        except Exception:
            return None
        if g.depth == 32:
            return Image.frombytes("RGBa", (g.width, g.height), raw.data, "raw", "BGRa").convert("RGBA")
        return Image.frombytes("RGB", (g.width, g.height), raw.data, "raw", "BGRX").convert("RGBA")

    def clean_grab(self, wid, rect):
        """`rect` (screen pixels) of the target window as the window itself draws it, or None when that is
        not possible: no compositor, the window is minimised, the area leaves the window. Windows drawn over
        it (menus, tooltips, dialogs) are painted on top, as the screen shows them.
        The overlay is never in this picture, so it need not be hidden (which made it blink)."""
        c = self.describe(wid)
        if rect["x"] < c["x"] or rect["y"] < c["y"] or rect["x"] + rect["w"] > c["x"] + c["w"] \
                or rect["y"] + rect["h"] > c["y"] + c["h"]:
            return None
        if self._top_frame(wid).get_attributes().map_state != X.IsViewable:
            return None  # minimised: the server would answer BadMatch to the pixmap request
        over = self.above(wid, rect)
        if isinstance(over, str):
            return None
        img = self.window_image(wid)
        if img is None or img.size != (c["w"], c["h"]) or img.getbbox() is None:
            return None  # nothing or all black: the compositor gave no pixels
        x, y = rect["x"] - c["x"], rect["y"] - c["y"]
        out = img.crop((x, y, x + rect["w"], y + rect["h"])).convert("RGBA")
        for w, g in over:  # what lies over the window, in stacking order, as the screen would show it
            layer = self._layer(w, g)
            if layer is None:
                return None
            ix0, iy0 = max(g.x, rect["x"]), max(g.y, rect["y"])
            ix1, iy1 = min(g.x + g.width, rect["x"] + rect["w"]), min(g.y + g.height, rect["y"] + rect["h"])
            piece = layer.crop((ix0 - g.x, iy0 - g.y, ix1 - g.x, iy1 - g.y))
            out.alpha_composite(piece, (ix0 - rect["x"], iy0 - rect["y"]))
        return out.convert("RGB")

    def outline(self, rect, t=4):
        """A frame around rect that stays until the returned function is called."""
        scr = self.d.screen()
        try:
            color = scr.default_colormap.alloc_color(0x7D00, 0xD300, 0xFC00).pixel
        except Exception:
            color = scr.white_pixel
        x, y, w, h = rect["x"] - t, rect["y"] - t, rect["w"] + 2 * t, rect["h"] + 2 * t
        wins = []
        for wx, wy, ww, wh in ((x, y, w, t), (x, y + h - t, w, t), (x, y, t, h), (x + w - t, y, t, h)):
            win = self.root.create_window(wx, wy, max(1, ww), max(1, wh), 0, scr.root_depth, X.InputOutput,
                                          X.CopyFromParent, background_pixel=color, override_redirect=True)
            win.map()
            wins.append(win)
        self.d.sync()

        def close():
            for win in wins:
                try:
                    win.destroy()
                except Exception:
                    pass
            self.d.sync()
        return close

    def flash(self, rect, seconds=1.2, t=5):
        scr = self.d.screen()
        try:
            color = scr.default_colormap.alloc_color(0x7D00, 0xD300, 0xFC00).pixel
        except Exception:
            color = scr.white_pixel
        x, y, w, h = rect["x"], rect["y"], rect["w"], rect["h"]
        wins = []
        for wx, wy, ww, wh in ((x, y, w, t), (x, y + h - t, w, t), (x, y, t, h), (x + w - t, y, t, h)):
            win = self.root.create_window(wx, wy, max(1, ww), max(1, wh), 0, scr.root_depth, X.InputOutput,
                                          X.CopyFromParent, background_pixel=color, override_redirect=True)
            win.map()
            wins.append(win)
        self.d.sync()
        time.sleep(seconds)
        for win in wins:
            win.destroy()
        self.d.sync()
        return True

    # ---- on-screen marker shown while the confirmation dialog is open
    def marker(self, points, r=24, t=3):
        scr = self.d.screen()
        try:
            red = scr.default_colormap.alloc_color(65535, 0, 0).pixel
        except Exception:
            red = scr.white_pixel
        wins = []
        for x, y in points:
            for wx, wy, ww, wh in ((x - r, y - r, 2 * r, t), (x - r, y + r - t, 2 * r, t),
                                   (x - r, y - r, t, 2 * r), (x + r - t, y - r, t, 2 * r)):
                w = self.root.create_window(wx, wy, ww, wh, 0, scr.root_depth, X.InputOutput,
                                            X.CopyFromParent, background_pixel=red, override_redirect=True)
                w.map()
                wins.append(w)
        self.d.sync()

        def close():
            for w in wins:
                try:
                    w.destroy()
                except Exception:
                    pass
            self.d.sync()
        return close
