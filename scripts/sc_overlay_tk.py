"""Windows surfaces of the ai-screen overlay: click-through, never-focused tkinter windows."""

import io
import time

NAVY = (11, 14, 36)


# ======================================================================== Windows surfaces (tkinter)

class TkSurface:
    def __init__(self, backend):
        import ctypes
        import tkinter as tk
        from ctypes import wintypes as wt
        self.tk, self.ctypes, self.wt = tk, ctypes, wt
        self.backend = backend
        self.root = tk.Tk()
        self.root.withdraw()
        self.items = []
        self.user32 = ctypes.WinDLL("user32")
        self.user32.GetParent.restype = wt.HWND
        self.user32.GetParent.argtypes = [wt.HWND]
        self.user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        self.user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
        self.user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.DWORD, ctypes.c_ubyte, wt.DWORD]
        self.user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
        self.hot_thread = None
        self.hot_tid = None
        self.hot_event = None

    def top(self, bg, colorkey=None):
        tl = self.tk.Toplevel(self.root)
        tl.overrideredirect(True)
        tl.attributes("-topmost", True)
        tl.configure(bg=bg)
        if colorkey:
            tl.attributes("-transparentcolor", colorkey)
        tl.withdraw()
        tl.update_idletasks()
        # click-through (LAYERED|TRANSPARENT), no taskbar button (TOOLWINDOW), never focused (NOACTIVATE)
        hwnd = self.user32.GetParent(tl.winfo_id())
        style = self.user32.GetWindowLongW(hwnd, -20)
        self.user32.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20 | 0x80 | 0x08000000)
        if not colorkey:
            self.user32.SetLayeredWindowAttributes(hwnd, 0, 255, 2)
        self.items.append(tl)
        return tl

    def box(self, rgb):
        return _TkBox(self, rgb)

    def image(self):
        return _TkImage(self)

    def ring(self, radius, thickness, rgb):
        return _TkRing(self, radius, thickness, rgb)

    def raise_all(self):
        for it in self.items:
            if it.winfo_viewable():
                it.lift()

    def flush(self):
        self.root.update()

    def sleep(self, s):
        end = time.time() + s
        while time.time() < end:
            self.root.update()
            time.sleep(0.03)

    def grab_hotkey(self, combo):
        """RegisterHotKey on a thread of its own with its own message loop: Tk's update() on the
        main thread would otherwise swallow a WM_HOTKEY that arrives while it runs."""
        import threading
        import sc_win
        mods, vk = 0x4000, 0  # MOD_NOREPEAT
        for part in combo.lower().split("+"):
            part = part.strip()
            if part in ("ctrl", "control"):
                mods |= 0x2
            elif part == "alt":
                mods |= 0x1
            elif part == "shift":
                mods |= 0x4
            elif part in ("super", "win"):
                mods |= 0x8
            else:
                vk = sc_win.VK.get(part) or (ord(part.upper()) if len(part) == 1 else 0)
        if not vk:
            return False
        ok, ready, pressed = [False], threading.Event(), threading.Event()
        ctypes, wt = self.ctypes, self.wt
        u32 = ctypes.WinDLL("user32")
        u32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        k32 = ctypes.WinDLL("kernel32")

        def loop():
            self.hot_tid = k32.GetCurrentThreadId()
            ok[0] = bool(u32.RegisterHotKey(None, 0xA15C, mods, vk))
            ready.set()
            if not ok[0]:
                return
            msg = wt.MSG()
            try:
                while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == 0x0312:  # WM_HOTKEY
                        pressed.set()
            finally:
                u32.UnregisterHotKey(None, 0xA15C)

        self.hot_thread = threading.Thread(target=loop, daemon=True)
        self.hot_thread.start()
        ready.wait(3)
        self.hot_event = pressed
        return ok[0]

    def ungrab_hotkey(self):
        if self.hot_thread and self.hot_tid:
            self.user32.PostThreadMessageW(self.hot_tid, 0x0012, 0, 0)  # WM_QUIT
            self.hot_thread.join(1)
        self.hot_thread = None

    def hotkey_pressed(self):
        if self.hot_event is not None and self.hot_event.is_set():
            self.hot_event.clear()
            return True
        return False


def _hex(rgb):
    return "#%02x%02x%02x" % rgb


class _TkBox:
    def __init__(self, s, rgb, colorkey=None):
        self.s, self.rgb = s, rgb
        self.tl = s.top(colorkey or _hex(rgb), colorkey)
        self.geom, self.mapped = None, False

    def color(self, rgb):
        if rgb != self.rgb:
            self.rgb = rgb
            self.tl.configure(bg=_hex(rgb))

    def show(self, x, y, w, h):
        g = f"{max(1, int(w))}x{max(1, int(h))}+{int(x)}+{int(y)}"
        if g != self.geom:
            self.tl.geometry(g)
            self.geom = g
        if not self.mapped:
            self.tl.deiconify()
            self.mapped = True

    def hide(self):
        if self.mapped:
            self.tl.withdraw()
            self.mapped = False


class _TkImage(_TkBox):
    def __init__(self, s):
        super().__init__(s, NAVY)
        self.lbl = s.tk.Label(self.tl, bd=0, highlightthickness=0)
        self.lbl.pack()
        self.size = (1, 1)

    def set(self, img):
        import base64
        buf = io.BytesIO()
        img.save(buf, "PNG")
        self.photo = self.s.tk.PhotoImage(data=base64.b64encode(buf.getvalue()))
        self.lbl.configure(image=self.photo)
        self.size = img.size
        self.geom = None

    def show(self, x, y, *_):
        super().show(x, y, *self.size)


class _TkRing(_TkBox):
    KEY = "#010203"  # transparent colour key

    def __init__(self, s, radius, thickness, rgb):
        super().__init__(s, rgb, colorkey=self.KEY)
        size = 2 * radius + 2
        self.half, self.size = radius + 1, (size, size)
        self.cv = s.tk.Canvas(self.tl, width=size, height=size, bg=self.KEY, highlightthickness=0, bd=0)
        self.cv.pack()
        o = thickness // 2 + 1
        self.oval = self.cv.create_oval(o, o, size - o, size - o, outline=_hex(rgb), width=thickness)
        self.dot = self.cv.create_oval(size // 2 - 3, size // 2 - 3, size // 2 + 3, size // 2 + 3,
                                       fill=_hex(rgb), outline="")

    def color(self, rgb):
        if rgb != self.rgb:
            self.rgb = rgb
            self.cv.itemconfigure(self.oval, outline=_hex(rgb))
            self.cv.itemconfigure(self.dot, fill=_hex(rgb))

    def show_at(self, x, y):
        super().show(x - self.half, y - self.half, *self.size)
