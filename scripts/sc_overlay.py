"""On-screen overlay for ai-screen, run as one background process (`screenctl _overlay`).

- a thin "orbit" frame around the target the agent works in, with two comets running
  along it, and a tag in its top-left corner naming the stop hotkey;
- the global stop hotkey (default Ctrl+Alt+Q): pauses the agent at once;
- highlights the agent asks for (`screenctl highlight`): a glowing box or ring with a caption.

Every overlay surface ignores the mouse, so it never gets in the way of clicks, and it
is hidden while screenctl captures the screen, so the agent never sees it.
The process exits when the agent has been idle for a while, after `screenctl done`,
or when the user stops the agent.
"""

import io
import os
import sys
import time

from PIL import Image, ImageDraw, ImageFont

from sc_i18n import T

CYAN = (125, 211, 252)
VIOLET = (167, 139, 250)
WHITE = (240, 249, 255)
ROSE = (251, 113, 133)
NAVY = (11, 14, 36)
# looks the user can pick in the app; "comets" None = a plain frame without running lights
STYLES = {
    "cosmic": {"name": ("Cosmic", "Космос"), "outer": VIOLET, "inner": CYAN, "comets": (WHITE, CYAN),
               "hl": CYAN, "pulse": WHITE, "hl_outer": VIOLET, "accent": CYAN},
    "minimal": {"name": ("Minimal", "Строгий"), "outer": (37, 99, 235), "inner": (96, 165, 250), "comets": None,
                "hl": (59, 130, 246), "pulse": (147, 197, 253), "hl_outer": (37, 99, 235), "accent": (96, 165, 250)},
    "bright": {"name": ("Bright", "Яркий"), "outer": (234, 88, 12), "inner": (253, 224, 71), "comets": ((255, 255, 255), (250, 204, 21)),
               "hl": (250, 204, 21), "pulse": (255, 255, 255), "hl_outer": (234, 88, 12), "accent": (250, 204, 21)},
}
THICK = 3          # frame thickness: violet band with a cyan line inside
GAP = 1        # space between the frame and the target
COMET = 54     # comet length, px
TICK = 0.04


def _font(size, bold=False):
    names = (["DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf"] if bold else
             ["DejaVuSans.ttf", "segoeui.ttf", "arial.ttf"])
    for d in ("/usr/share/fonts/truetype/dejavu", r"C:\Windows\Fonts"):
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def render_tag(text, hint, accent=CYAN):
    """The label: a small planet, a title and the hotkey hint, on a dark plate."""
    f1, f2 = _font(12, True), _font(12)
    pad, gap, icon = 9, 10, 14
    w1 = f1.getbbox(text)[2]
    w2 = f2.getbbox(hint)[2] if hint else 0
    w = pad + icon + 7 + w1 + (gap + 1 + gap + w2 if hint else 0) + pad
    h = 24
    img = Image.new("RGB", (w, h), NAVY)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, h - 1], outline=tuple(int(c * .55) for c in accent))
    d.line([(1, h - 2), (w - 2, h - 2)], fill=tuple(int(c * .35) for c in VIOLET))
    cx, cy = pad + icon // 2, h // 2
    d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=accent)
    d.arc([cx - 8, cy - 4, cx + 8, cy + 4], 200, 340, fill=VIOLET, width=1)
    x = pad + icon + 7
    d.text((x, 5), text, font=f1, fill=WHITE)
    if hint:
        x += w1 + gap
        d.line([(x, 6), (x, h - 7)], fill=(60, 66, 110))
        d.text((x + 1 + gap, 5), hint, font=f2, fill=(196, 202, 240))
    return img


def render_caption(text, accent=CYAN):
    f = _font(13, True)
    w = f.getbbox(text)[2] + 22
    img = Image.new("RGB", (w, 28), NAVY)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, 27], outline=accent)
    d.text((11, 6), text, font=f, fill=WHITE)
    return img


def hotkey_label(combo):
    names = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift", "super": "Win", "win": "Win"}
    return "+".join(names.get(p.strip().lower(), p.strip().upper()) for p in combo.split("+"))


def perimeter_point(r, p):
    """Point at distance p (clockwise from top-left) along the outline of rect r."""
    x, y, w, h = r
    p %= 2 * (w + h)
    if p < w:
        return x + p, y, "top"
    p -= w
    if p < h:
        return x + w - THICK, y + p, "right"
    p -= h
    if p < w:
        return x + w - p, y + h - THICK, "bottom"
    p -= w
    return x, y + h - p, "left"


# ======================================================================== controller

class Controller:
    def __init__(self, surf, core):
        self.s, self.core = surf, core
        self.cfg = core.load_config()
        self.frame = [surf.box(VIOLET) for _ in range(4)] + [surf.box(CYAN) for _ in range(4)]
        self.comets = [surf.box(WHITE), surf.box(CYAN)]
        self.tag = surf.image()
        self.hl_box = [surf.box(CYAN) for _ in range(4)] + [surf.box(VIOLET) for _ in range(4)]
        self.hl_ring = surf.ring(30, 4, CYAN)
        self.hl_cap = surf.image()
        self.hotkey = self.cfg.get("stop_hotkey", "ctrl+alt+q")
        self.hotkey_ok = surf.grab_hotkey(self.hotkey)
        self.tag_ready = False
        self.st, self.st_mtime, self.t_state = {}, 0, 0
        self.phase = 0.0
        self.hidden_for_capture = False
        self.hl_id = None
        self.style, self.cfg_mtime = None, None
        self.t_status = 0
        self.apply_style()
        self.write_status()

    def write_status(self):
        """Heartbeat: screenctl acts only while this process runs and holds the stop hotkey."""
        import json
        now = time.time()
        if now - self.t_status < 1.0:
            return
        self.t_status = now
        try:
            tmp = self.core.OVERLAY_STATUS + f".{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "hotkey_ok": bool(self.hotkey_ok), "hotkey": self.hotkey,
                           "time": now}, f)
            os.replace(tmp, self.core.OVERLAY_STATUS)
        except OSError:
            pass  # next tick tries again

    # ---- style
    def apply_style(self):
        """Re-read config.json when it changes: the user may switch the look while the agent works."""
        try:
            m = max(os.stat(p).st_mtime if os.path.exists(p) else 0
                    for p in (self.core.CONFIG_FILE, self.core.SETTINGS_FILE))
        except OSError:
            m = 0
        if m == self.cfg_mtime and self.style is not None:
            return
        self.cfg_mtime = m
        self.cfg = self.core.load_config()
        st = STYLES.get(self.cfg.get("overlay_style"), STYLES["cosmic"])
        self.style = st
        for b in self.frame[:4]:
            b.color(st["outer"])
        for b in self.frame[4:]:
            b.color(st["inner"])
        for b, col in zip(self.comets, st["comets"] or (WHITE, WHITE)):
            b.color(col)
        for b in self.hl_box[4:]:
            b.color(st["hl_outer"])
        self.tag_ready = False
        self.hl_id = None  # re-render the caption in the new colours

    # ---- state
    def poll_state(self):
        try:
            m = os.stat(self.core.STATE_FILE).st_mtime
        except OSError:
            m = 0
        if m != self.st_mtime or time.time() - self.t_state > 1.0:
            self.st_mtime, self.t_state = m, time.time()
            self.st = self.core.load_state()

    def capture_requested(self):
        try:
            return time.time() - os.stat(os.path.join(self.core.STATE_DIR, "capture.req")).st_mtime < 3
        except OSError:
            return False

    def ack_capture(self):
        with open(os.path.join(self.core.STATE_DIR, "capture.ack"), "w") as f:
            f.write(str(time.time()))

    def target_rect(self):
        t = self.st.get("target") or {"kind": "screen"}
        be = self.s.backend
        if t["kind"] == "window":
            if not be.exists(t["id"]):
                return None
            d = be.describe(t["id"])
            if "hidden" in d["state"]:
                return None
            return d["x"], d["y"], d["w"], d["h"], True
        if t["kind"] == "monitor":
            for m in be.monitors():
                if m["name"] == t["name"]:
                    return m["x"], m["y"], m["w"], m["h"], False
            return None
        if t["kind"] == "region":
            return t["x"], t["y"], t["w"], t["h"], False
        x, y, w, h = be.screen_rect()
        return x, y, w, h, False

    # ---- drawing
    def hide_frame(self):
        for b in self.frame + self.comets:
            b.hide()
        self.tag.hide()

    def hide_highlight(self):
        for b in self.hl_box:
            b.hide()
        self.hl_ring.hide()
        self.hl_cap.hide()

    def draw_frame(self, r):
        sx, sy, sw, sh = self.s.backend.screen_rect()
        x, y, w, h, outside = r
        if outside:  # around a window: just outside its client area, over its own borders
            x, y, w, h = x - GAP - THICK, y - GAP - THICK, w + 2 * (GAP + THICK), h + 2 * (GAP + THICK)
        x0, y0 = max(sx, x), max(sy, y)
        x1, y1 = min(sx + sw, x + w), min(sy + sh, y + h)
        x, y, w, h = x0, y0, x1 - x0, y1 - y0
        if w < 20 or h < 20:
            return self.hide_frame()
        v, c = self.frame[:4], self.frame[4:]
        v[0].show(x, y, w, THICK); v[1].show(x, y + h - THICK, w, THICK)
        v[2].show(x, y, THICK, h); v[3].show(x + w - THICK, y, THICK, h)
        c[0].show(x + 1, y + 1, w - 2, 1); c[1].show(x + 1, y + h - 2, w - 2, 1)
        c[2].show(x + 1, y + 1, 1, h - 2); c[3].show(x + w - 2, y + 1, 1, h - 2)
        per = 2 * (w + h)
        for i, comet in enumerate(self.comets):
            if not self.style["comets"]:
                comet.hide()
                continue
            px, py, edge = perimeter_point((x, y, w, h), self.phase * per + i * per / 2)
            if edge in ("top", "bottom"):
                ln = min(COMET, w)
                cx = px if edge == "top" else px - ln
                comet.show(max(x, min(cx, x + w - ln)), py, ln, THICK)
            else:
                ln = min(COMET, h)
                cy = py if edge == "right" else py - ln
                comet.show(px, max(y, min(cy, y + h - ln)), THICK, ln)
        self.phase = (self.phase + 0.0025) % 1.0
        if not self.tag_ready:
            hint = (T(f"{hotkey_label(self.hotkey)} — stop the agent", f"{hotkey_label(self.hotkey)} — отключить агента")
                    if self.hotkey_ok else T("pointer to the top-left corner — stop the agent",
                                             "мышь в левый верхний угол — отключить агента"))
            self.tag.set(render_tag(T("ai-screen · agent working here", "ai-screen · агент работает здесь"),
                                    hint, self.style["accent"]))
            self.tag_ready = True
        th = self.tag.size[1]
        self.tag.show(x, y - th if y - th >= sy else y + THICK + 2)  # above the corner, or inside if no room

    def draw_highlight(self):
        hl = self.st.get("highlight")
        if not hl or hl.get("until", 0) < time.time():
            self.hide_highlight()
            self.hl_id = None
            return
        if hl.get("id") != self.hl_id:
            self.hl_id = hl.get("id")
            if hl.get("say"):
                self.hl_cap.set(render_caption(hl["say"], self.style["accent"]))
            else:
                self.hl_cap.hide()
        pulse = int(time.time() * 2.2) % 2 == 0
        x, y, w, h = hl["x"], hl["y"], hl["w"], hl["h"]
        if w > 0 and h > 0:
            self.hl_ring.hide()
            m = 6  # a little outside the found area, so the box does not cover it
            bx, by, bw, bh = x - m, y - m, w + 2 * m, h + 2 * m
            inner, outer = self.hl_box[:4], self.hl_box[4:]
            for b in inner:
                b.color(self.style["pulse"] if pulse else self.style["hl"])
            inner[0].show(bx, by, bw, 3); inner[1].show(bx, by + bh - 3, bw, 3)
            inner[2].show(bx, by, 3, bh); inner[3].show(bx + bw - 3, by, 3, bh)
            outer[0].show(bx - 2, by - 2, bw + 4, 1); outer[1].show(bx - 2, by + bh + 1, bw + 4, 1)
            outer[2].show(bx - 2, by - 2, 1, bh + 4); outer[3].show(bx + bw + 1, by - 2, 1, bh + 4)
            cap_x, cap_y = bx, by + bh + 6
        else:
            for b in self.hl_box:
                b.hide()
            self.hl_ring.color(self.style["pulse"] if pulse else self.style["hl"])
            self.hl_ring.show_at(x, y)
            cap_x, cap_y = x + 36, y - 14
        if hl.get("say"):
            sx, sy, sw, sh = self.s.backend.screen_rect()
            cw, ch = self.hl_cap.size
            if cap_y + ch > sy + sh:
                cap_y = (y - 12 - ch) if w > 0 else y + 36
            self.hl_cap.show(max(sx, min(cap_x, sx + sw - cw)), cap_y)

    # ---- one tick; False ends the process
    def tick(self):
        if self.s.hotkey_pressed():
            return self.stop_by_hotkey()
        self.poll_state()
        self.apply_style()
        self.write_status()
        now = time.time()
        active = not self.core.is_paused(self.st) and self.st.get("active_until", 0) >= now
        highlighting = (self.st.get("highlight") or {}).get("until", 0) >= now
        if not active and not highlighting:
            return False
        if self.capture_requested():
            if not self.hidden_for_capture:
                self.hide_frame()
                self.hide_highlight()
                self.s.flush()
                self.hidden_for_capture = True
            self.ack_capture()
            return True
        self.hidden_for_capture = False
        try:
            self.draw(active)
        except Exception as e:  # a drawing bug must never take the stop hotkey down with it
            if not getattr(self, "draw_failed", False):
                import traceback
                self.core.log(f"overlay: drawing failed, the stop hotkey keeps working: {type(e).__name__}: {e} | "
                              + traceback.format_exc().strip().splitlines()[-3].strip())
            self.draw_failed = True
        return True

    def draw(self, active):
        r = None
        if active:
            try:
                r = self.target_rect()
            except Exception:
                r = None
        if r:
            self.draw_frame(r)
        else:
            self.hide_frame()
        self.draw_highlight()
        self.s.raise_all()
        self.s.flush()

    def stop_by_hotkey(self):
        try:
            self.core.set_paused(True, "hotkey")  # the flag file first: it cannot be lost to a busy state.json
        except OSError:
            with open(self.core.PAUSE_FILE, "w") as f:
                f.write(f"{time.time()} hotkey\n")
        try:
            self.core.log(f"hotkey: agent STOPPED by the user ({hotkey_label(self.hotkey)})")
        except OSError:
            pass
        self.hide_frame()
        self.hide_highlight()
        msg = self.s.image()
        msg.set(render_tag(T("ai-screen · agent stopped", "ai-screen · агент отключён"),
                           T("to resume: the app or `screenctl resume`", "включить снова: панель или screenctl resume"),
                           ROSE))
        mons = self.s.backend.monitors()
        m = next((m for m in mons if m.get("primary")), mons[0])
        msg.show(m["x"] + (m["w"] - msg.size[0]) // 2, m["y"] + 40)
        self.s.raise_all()
        self.s.sleep(2.5)
        msg.hide()
        self.s.flush()
        return False

    def close(self):
        self.hide_frame()
        self.hide_highlight()
        self.s.ungrab_hotkey()
        self.s.flush()


# ======================================================================== X11 surfaces

class X11Surface:
    def __init__(self, backend):
        from Xlib import X, XK, error
        from Xlib.ext import shape
        self.X, self.XK, self.error, self.shape = X, XK, error, shape
        self.backend = backend
        self.d = backend.d
        self.root = backend.root
        self.scr = self.d.screen()
        self.items = []
        self.grabs = []
        self.hot = None
        self.has_shape = self.d.has_extension("SHAPE")
        self._pixels = {}

    def pixel(self, rgb):
        if rgb not in self._pixels:
            self._pixels[rgb] = self.scr.default_colormap.alloc_color(*(v * 257 for v in rgb)).pixel
        return self._pixels[rgb]

    def window(self, bg):
        X = self.X
        win = self.root.create_window(-100, -100, 1, 1, 0, self.scr.root_depth, X.InputOutput, X.CopyFromParent,
                                      background_pixel=bg, override_redirect=True)
        if self.has_shape:  # click-through: an empty input region
            win.shape_rectangles(self.shape.SO.Set, self.shape.SK.Input, X.Unsorted, 0, 0, [])
        self.items.append(win)
        return win

    def box(self, rgb):
        return _XBox(self, rgb)

    def image(self):
        return _XImage(self)

    def ring(self, radius, thickness, rgb):
        return _XRing(self, radius, thickness, rgb)

    def raise_all(self):
        for it in self.items:
            try:
                it.configure(stack_mode=self.X.Above)
            except Exception:
                pass

    def flush(self):
        self.d.flush()

    def sleep(self, s):
        self.d.flush()
        time.sleep(s)

    def grab_hotkey(self, combo):
        X = self.X
        mods, key = 0, None
        for part in combo.lower().split("+"):
            part = part.strip()
            if part in ("ctrl", "control"):
                mods |= X.ControlMask
            elif part == "alt":
                mods |= X.Mod1Mask
            elif part == "shift":
                mods |= X.ShiftMask
            elif part in ("super", "win"):
                mods |= X.Mod4Mask
            else:
                key = part
        if not key:
            return False
        ks = ord(key) if len(key) == 1 else (self.XK.string_to_keysym(key) or self.XK.string_to_keysym(key.capitalize()))
        kc = self.d.keysym_to_keycode(ks) if ks else 0
        if not kc:
            return False
        ec = self.error.CatchError(self.error.BadAccess)
        for extra in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):  # Caps/Num Lock on or off
            self.root.grab_key(kc, mods | extra, True, X.GrabModeAsync, X.GrabModeAsync, onerror=ec)
            self.grabs.append((kc, mods | extra))
        self.d.sync()
        if ec.get_error():
            self.ungrab_hotkey()
            return False
        self.hot = kc
        return True

    def ungrab_hotkey(self):
        for kc, m in self.grabs:
            try:
                self.root.ungrab_key(kc, m)
            except Exception:
                pass
        self.grabs = []

    def hotkey_pressed(self):
        hit = False
        while self.d.pending_events():
            ev = self.d.next_event()
            if ev.type == self.X.KeyPress and self.hot and ev.detail == self.hot:
                hit = True
        return hit


class _XBox:
    def __init__(self, s, rgb):
        self.s, self.rgb = s, rgb
        self.w = s.window(s.pixel(rgb))
        self.geom, self.mapped = None, False

    def color(self, rgb):
        if rgb != self.rgb:
            self.rgb = rgb
            self.w.change_attributes(background_pixel=self.s.pixel(rgb))
            self.w.clear_area()

    def show(self, x, y, w, h):
        g = (int(x), int(y), max(1, int(w)), max(1, int(h)))
        if g != self.geom:
            self.w.configure(x=g[0], y=g[1], width=g[2], height=g[3])
            self.geom = g
        if not self.mapped:
            self.w.map()
            self.mapped = True

    def hide(self):
        if self.mapped:
            self.w.unmap()
            self.mapped = False


class _XImage(_XBox):
    def __init__(self, s):
        super().__init__(s, NAVY)
        self.size = (1, 1)
        self.pm = None

    def set(self, img):
        s = self.s
        self.size = img.size
        if self.pm is not None:
            self.pm.free()
        # the server repaints from this pixmap by itself: no Expose handling needed
        self.pm = s.root.create_pixmap(img.width, img.height, s.scr.root_depth)
        gc = self.pm.create_gc()
        self.pm.put_pil_image(gc, 0, 0, img.convert("RGB"))
        gc.free()
        self.w.change_attributes(background_pixmap=self.pm)
        self.geom = None
        self.w.clear_area()

    def show(self, x, y, *_):
        super().show(x, y, *self.size)


class _XRing(_XBox):
    def __init__(self, s, radius, thickness, rgb):
        super().__init__(s, rgb)
        X = s.X
        size = 2 * radius + 2
        self.half, self.size = radius + 1, (size, size)
        self.w.configure(width=size, height=size)
        if s.has_shape:  # cut the square window down to a ring with a dot in the middle
            pm = self.w.create_pixmap(size, size, 1)
            gc = pm.create_gc(foreground=0, background=0)
            pm.fill_rectangle(gc, 0, 0, size, size)
            gc.change(foreground=1, line_width=thickness)
            o = thickness // 2 + 1
            pm.arc(gc, o, o, size - 2 * o, size - 2 * o, 0, 360 * 64)
            pm.fill_arc(gc, size // 2 - 3, size // 2 - 3, 6, 6, 0, 360 * 64)
            self.w.shape_mask(s.shape.SO.Set, s.shape.SK.Bounding, 0, 0, pm)
            self.w.shape_rectangles(s.shape.SO.Set, s.shape.SK.Input, X.Unsorted, 0, 0, [])
            gc.free()
            pm.free()

    def show_at(self, x, y):
        super().show(x - self.half, y - self.half, *self.size)


# ======================================================================== entry points

def run(core):
    """Body of `screenctl _overlay`: one instance per user, guarded by a lock file."""
    os.makedirs(core.STATE_DIR, exist_ok=True)
    lock = open(os.path.join(core.STATE_DIR, "overlay.lock"), "a+")
    if not _try_lock(lock):
        return  # another overlay is already running
    try:
        be = core.get_backend()
        if core.IS_WIN:
            try:
                from sc_overlay_tk import TkSurface
                surf = TkSurface(be)
            except Exception as e:
                core.log(f"overlay: no tkinter ({e}); frame and hotkey disabled")
                return
        else:
            surf = X11Surface(be)
        ctl = Controller(surf, core)
        if not ctl.hotkey_ok:
            core.log(f"overlay: hotkey {hotkey_label(ctl.hotkey)} is taken by another program; "
                     "the agent is refused until it is free")
        try:
            while ctl.tick():
                time.sleep(TICK)
        except KeyboardInterrupt:
            pass
        except Exception as e:  # it runs detached: the log is the only place a crash can show up
            import traceback
            core.log(f"overlay: crashed: {type(e).__name__}: {e} | "
                     + traceback.format_exc().strip().splitlines()[-3].strip())
        finally:
            try:
                ctl.close()
            except Exception:
                pass
    finally:
        try:
            os.remove(core.OVERLAY_STATUS)  # no frame, no hotkey: screenctl must not act
        except OSError:
            pass
        _unlock(lock)


def _try_lock(f):
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(f):
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    f.close()


def is_running(core):
    try:
        f = open(os.path.join(core.STATE_DIR, "overlay.lock"), "a+")
    except OSError:
        return False
    if _try_lock(f):
        _unlock(f)
        return False
    f.close()
    return True
