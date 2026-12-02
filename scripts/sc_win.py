"""Windows backend for screenctl: user32 via ctypes for windows and input, Pillow for capture.

The process declares itself per-monitor DPI aware before anything else, so window
rectangles, cursor positions and screenshots are all in the same physical pixels.
"""

import ctypes
import os
import time
from ctypes import wintypes as wt

from sc_common import Fail

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except OSError:
    dwmapi = None


def _dpi_aware():
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
    except AttributeError:
        pass


_dpi_aware()

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wt.DWORD),
                ("szDevice", wt.WCHAR * 32)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(RECT), wt.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


def _fn(dll, name, res, *args):
    f = getattr(dll, name)
    f.restype = res
    f.argtypes = list(args)
    return f


EnumWindows = _fn(user32, "EnumWindows", wt.BOOL, WNDENUMPROC, wt.LPARAM)
IsWindow = _fn(user32, "IsWindow", wt.BOOL, wt.HWND)
IsWindowVisible = _fn(user32, "IsWindowVisible", wt.BOOL, wt.HWND)
IsIconic = _fn(user32, "IsIconic", wt.BOOL, wt.HWND)
IsZoomed = _fn(user32, "IsZoomed", wt.BOOL, wt.HWND)
GetWindowTextLengthW = _fn(user32, "GetWindowTextLengthW", ctypes.c_int, wt.HWND)
GetWindowTextW = _fn(user32, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
GetClassNameW = _fn(user32, "GetClassNameW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_GWL = "GetWindowLongPtrW" if hasattr(user32, "GetWindowLongPtrW") else "GetWindowLongW"
GetWindowLongPtrW = _fn(user32, _GWL, ctypes.c_ssize_t, wt.HWND, ctypes.c_int)
GetWindow = _fn(user32, "GetWindow", wt.HWND, wt.HWND, wt.UINT)
GetWindowRect = _fn(user32, "GetWindowRect", wt.BOOL, wt.HWND, ctypes.POINTER(RECT))
GetForegroundWindow = _fn(user32, "GetForegroundWindow", wt.HWND)
GetShellWindow = _fn(user32, "GetShellWindow", wt.HWND)
SetForegroundWindow = _fn(user32, "SetForegroundWindow", wt.BOOL, wt.HWND)
BringWindowToTop = _fn(user32, "BringWindowToTop", wt.BOOL, wt.HWND)
ShowWindow = _fn(user32, "ShowWindow", wt.BOOL, wt.HWND, ctypes.c_int)
GetWindowThreadProcessId = _fn(user32, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
AttachThreadInput = _fn(user32, "AttachThreadInput", wt.BOOL, wt.DWORD, wt.DWORD, wt.BOOL)
GetCurrentThreadId = _fn(kernel32, "GetCurrentThreadId", wt.DWORD)
OpenProcess = _fn(kernel32, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
QueryFullProcessImageNameW = _fn(kernel32, "QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD,
                                 wt.LPWSTR, ctypes.POINTER(wt.DWORD))
CloseHandle = _fn(kernel32, "CloseHandle", wt.BOOL, wt.HANDLE)
GetModuleHandleW = _fn(kernel32, "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
GetProcessTimes = _fn(kernel32, "GetProcessTimes", wt.BOOL, wt.HANDLE, ctypes.POINTER(wt.FILETIME),
                      ctypes.POINTER(wt.FILETIME), ctypes.POINTER(wt.FILETIME), ctypes.POINTER(wt.FILETIME))
GetSystemMetrics = _fn(user32, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
EnumDisplayMonitors = _fn(user32, "EnumDisplayMonitors", wt.BOOL, wt.HDC, ctypes.POINTER(RECT),
                          MONITORENUMPROC, wt.LPARAM)
GetMonitorInfoW = _fn(user32, "GetMonitorInfoW", wt.BOOL, wt.HMONITOR, ctypes.POINTER(MONITORINFOEXW))
GetCursorPos = _fn(user32, "GetCursorPos", wt.BOOL, ctypes.POINTER(POINT))
SetCursorPos = _fn(user32, "SetCursorPos", wt.BOOL, ctypes.c_int, ctypes.c_int)
SendInput = _fn(user32, "SendInput", wt.UINT, wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
MapVirtualKeyW = _fn(user32, "MapVirtualKeyW", wt.UINT, wt.UINT, wt.UINT)
VkKeyScanW = _fn(user32, "VkKeyScanW", ctypes.c_short, wt.WCHAR)
WindowFromPoint = _fn(user32, "WindowFromPoint", wt.HWND, POINT)
GetAncestor = _fn(user32, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
SetWindowsHookExW = _fn(user32, "SetWindowsHookExW", ctypes.c_void_p, ctypes.c_int, HOOKPROC,
                        wt.HINSTANCE, wt.DWORD)
CallNextHookEx = _fn(user32, "CallNextHookEx", LRESULT, ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM)
UnhookWindowsHookEx = _fn(user32, "UnhookWindowsHookEx", wt.BOOL, ctypes.c_void_p)
PeekMessageW = _fn(user32, "PeekMessageW", wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
GetAsyncKeyState = _fn(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
if dwmapi is not None:
    DwmGetWindowAttribute = _fn(dwmapi, "DwmGetWindowAttribute", ctypes.c_long, wt.HWND, wt.DWORD,
                                ctypes.c_void_p, wt.DWORD)
else:
    DwmGetWindowAttribute = None

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSE_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL, WHEEL_DELTA = 0x0800, 0x1000, 120
GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = -20, 0x80, 0x40000, 0x08000000
GWL_STYLE, WS_POPUP = -16, 0x80000000
SHELL_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "NotifyIconOverflowWindow"}
POPUP_MARGIN = 40  # a dropdown may hang just outside the window it belongs to
GW_OWNER, GA_ROOT, GA_ROOTOWNER = 4, 2, 3
VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14

VK = {
    "control_l": 0x11, "alt_l": 0x12, "shift_l": 0x10, "super_l": 0x5B,
    "return": 0x0D, "escape": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "prior": 0x21, "next": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "menu": 0x5D, "print": 0x2C,
    "minus": 0xBD, "plus": 0xBB, "equal": 0xBB, "comma": 0xBC, "period": 0xBE, "slash": 0xBF,
    "backslash": 0xDC, "semicolon": 0xBA, "apostrophe": 0xDE, "grave": 0xC0,
    "bracketleft": 0xDB, "bracketright": 0xDD, "caps_lock": 0x14, "pause": 0x13,
    "num_lock": 0x90, "scroll_lock": 0x91,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90}


# clipboard (type --paste): text only; the user's previous text is put back after the paste
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
PASTE_SETTLE_S = 0.25
CLIPBOARD_TRIES = 20
_GlobalAlloc = _fn(kernel32, "GlobalAlloc", wt.HGLOBAL, wt.UINT, ctypes.c_size_t)
_GlobalLock = _fn(kernel32, "GlobalLock", ctypes.c_void_p, wt.HGLOBAL)
_GlobalUnlock = _fn(kernel32, "GlobalUnlock", wt.BOOL, wt.HGLOBAL)
_OpenClipboard = _fn(user32, "OpenClipboard", wt.BOOL, wt.HWND)
_CloseClipboard = _fn(user32, "CloseClipboard", wt.BOOL)
_EmptyClipboard = _fn(user32, "EmptyClipboard", wt.BOOL)
_GetClipboardData = _fn(user32, "GetClipboardData", wt.HANDLE, wt.UINT)
_SetClipboardData = _fn(user32, "SetClipboardData", wt.HANDLE, wt.UINT, wt.HANDLE)
_IsClipboardFormatAvailable = _fn(user32, "IsClipboardFormatAvailable", wt.BOOL, wt.UINT)


def _open_clipboard():
    for _ in range(CLIPBOARD_TRIES):  # another program may hold it for a moment
        if _OpenClipboard(None):
            return
        time.sleep(0.02)
    raise Fail("the clipboard is busy (another program holds it); try again")


def clipboard_text():
    """The clipboard's text, or None when it holds no text (an image, files, nothing)."""
    _open_clipboard()
    try:
        if not _IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        h = _GetClipboardData(CF_UNICODETEXT)
        p = _GlobalLock(h) if h else None
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            _GlobalUnlock(h)
    finally:
        _CloseClipboard()


def set_clipboard_text(text):
    data = (text + "\0").encode("utf-16-le")
    h = _GlobalAlloc(GMEM_MOVEABLE, len(data))
    p = _GlobalLock(h)
    if not p:
        raise Fail("could not put the text on the clipboard (out of memory)")
    ctypes.memmove(p, data, len(data))
    _GlobalUnlock(h)
    _open_clipboard()
    try:
        _EmptyClipboard()
        if not _SetClipboardData(CF_UNICODETEXT, h):
            raise Fail("could not put the text on the clipboard")
    finally:
        _CloseClipboard()


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    if SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
        raise Fail("SendInput was blocked (the target may run as administrator while screenctl does not, "
                   "or the secure desktop / UAC prompt is active)")


def _mouse(flags, data=0):
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _key(vk=0, scan=0, flags=0):
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def _vk_event(vk, up):
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0)
    return _key(vk, MapVirtualKeyW(vk, 0), flags)


class Backend:
    name = "win32"

    # ---- geometry
    def screen_rect(self):
        return (GetSystemMetrics(76), GetSystemMetrics(77),  # SM_X/YVIRTUALSCREEN
                GetSystemMetrics(78), GetSystemMetrics(79))  # SM_CX/CYVIRTUALSCREEN

    def monitors(self):
        out = []

        @MONITORENUMPROC
        def cb(hmon, _hdc, _rect, _lp):
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                out.append({"name": mi.szDevice.replace("\\\\.\\", ""), "primary": bool(mi.dwFlags & 1),
                            "x": r.left, "y": r.top, "w": r.right - r.left, "h": r.bottom - r.top})
            return True

        EnumDisplayMonitors(None, None, cb, 0)
        out.sort(key=lambda m: (not m["primary"], m["x"], m["y"]))
        for i, m in enumerate(out):
            m["index"] = i
        if not out:
            x, y, w, h = self.screen_rect()
            out = [{"index": 0, "name": "screen", "primary": True, "x": x, "y": y, "w": w, "h": h}]
        return out

    def grab(self, bbox):
        from PIL import ImageGrab  # lazy: commands without images do not pay for Pillow
        return ImageGrab.grab(bbox=bbox, all_screens=True)

    # ---- windows
    def _is_app_window(self, h):
        if not IsWindowVisible(h) or GetWindowTextLengthW(h) == 0:
            return False
        if DwmGetWindowAttribute is not None:
            cloaked = wt.DWORD(0)
            if DwmGetWindowAttribute(h, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 \
                    and cloaked.value:
                return False  # hidden UWP frames and windows on other virtual desktops
        ex = GetWindowLongPtrW(h, GWL_EXSTYLE)
        if ex & WS_EX_APPWINDOW:
            return True
        if ex & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE):
            return False
        return not GetWindow(h, GW_OWNER)

    def clients(self):
        """Top-level application windows, topmost first (EnumWindows walks the Z order)."""
        out = []

        @WNDENUMPROC
        def cb(h, _lp):
            if h and self._is_app_window(h):
                out.append(int(h))
            return True

        EnumWindows(cb, 0)
        return out

    def exists(self, wid):
        return bool(IsWindow(wid))

    def active(self):
        return int(GetForegroundWindow() or 0)

    def _rect(self, h):
        r = RECT()
        # the extended frame excludes the invisible resize borders Windows 10/11 adds
        if DwmGetWindowAttribute is None or DwmGetWindowAttribute(
                h, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) != 0:
            GetWindowRect(h, ctypes.byref(r))
        return {"x": r.left, "y": r.top, "w": max(1, r.right - r.left), "h": max(1, r.bottom - r.top)}

    def _process_name(self, h):
        pid = wt.DWORD(0)
        GetWindowThreadProcessId(h, ctypes.byref(pid))
        hp = OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hp:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(len(buf))
            if QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            CloseHandle(hp)
        return ""

    def describe(self, wid):
        n = GetWindowTextLengthW(wid)
        buf = ctypes.create_unicode_buffer(n + 1)
        GetWindowTextW(wid, buf, n + 1)
        cls = self._process_name(wid)
        if not cls:
            cbuf = ctypes.create_unicode_buffer(256)
            GetClassNameW(wid, cbuf, 256)
            cls = cbuf.value
        state = []
        if IsIconic(wid):
            state.append("hidden")
        if IsZoomed(wid):
            state.append("maximized")
        return {"title": buf.value, "class": cls, "state": state, **self._rect(wid)}

    def activate(self, wid):
        if IsIconic(wid):
            ShowWindow(wid, 9)  # SW_RESTORE
        fg = GetForegroundWindow()
        me = GetCurrentThreadId()
        other = GetWindowThreadProcessId(fg, None) if fg else 0
        # sharing input state with the current foreground thread lifts the focus-stealing lock
        attached = bool(other and other != me and AttachThreadInput(me, other, True))
        try:
            BringWindowToTop(wid)
            SetForegroundWindow(wid)
        finally:
            if attached:
                AttachThreadInput(me, other, False)
        for _ in range(20):
            if self.active() == wid:
                break
            time.sleep(0.05)
        time.sleep(0.15)  # let it repaint before anyone looks at it
        return self.active() == wid

    # ---- who owns a window / a point (input goes only into the target)
    def _pid(self, h):
        pid = wt.DWORD(0)
        GetWindowThreadProcessId(h, ctypes.byref(pid))
        return int(pid.value)

    def process_ident(self, wid):
        """(pid, creation time) of the program that owns the window: an HWND alone can be reused."""
        pid = self._pid(wid)
        hp = OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hp:
            return pid, None
        try:
            ft = [wt.FILETIME() for _ in range(4)]
            if GetProcessTimes(hp, *(ctypes.byref(f) for f in ft)):
                return pid, (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime
        finally:
            CloseHandle(hp)
        return pid, None

    def window_info(self, h):
        if not h:
            return None
        root = int(GetAncestor(h, GA_ROOT) or h)
        n = GetWindowTextLengthW(root)
        buf = ctypes.create_unicode_buffer(n + 1)
        GetWindowTextW(root, buf, n + 1)
        return {"hwnd": root, "owner": int(GetAncestor(h, GA_ROOTOWNER) or root), "pid": self._pid(root),
                "title": buf.value, "class": self._process_name(root), "app": self._is_app_window(root)}

    def window_at(self, x, y):
        return self.window_info(WindowFromPoint(POINT(int(x), int(y))))

    def foreground_info(self):
        return self.window_info(GetForegroundWindow())

    def belongs_to(self, info, target):
        """The target itself, a window it owns (dialogs, menus), or a popup of the same program
        lying on/next to the target. The shell (taskbar, desktop, tray) never counts."""
        if not info:
            return False
        if target in (info["hwnd"], info["owner"]):
            return True
        h = info["hwnd"]
        for _ in range(16):  # walk the owner chain: a dialog of a dialog of the target
            h = int(GetWindow(h, GW_OWNER) or 0)
            if not h:
                break
            if h == target:
                return True
        h = info["hwnd"]
        cls = self._class(h)
        if cls in SHELL_CLASSES or info["pid"] != self._pid(target) or info["app"]:
            return False
        if (info.get("class") or "").lower() == "explorer.exe":
            return False  # same pid as an Explorer window would include the taskbar and the desktop
        if cls != "#32768" and not (GetWindowLongPtrW(h, GWL_STYLE) & WS_POPUP):
            return False
        a, b = self._rect(h), self._rect(target)
        m = POPUP_MARGIN
        return (a["x"] < b["x"] + b["w"] + m and b["x"] - m < a["x"] + a["w"]
                and a["y"] < b["y"] + b["h"] + m and b["y"] - m < a["y"] + a["h"])

    def _class(self, h):
        buf = ctypes.create_unicode_buffer(256)
        GetClassNameW(h, buf, 256)
        return buf.value

    def find_client(self, wid):
        root = GetAncestor(wid, GA_ROOT)
        return int(root) if root else 0

    def pick(self, timeout):
        """Next left click anywhere selects the window under it; the click itself is swallowed."""
        state = {"pt": None, "up": False, "cancel": False}

        @HOOKPROC
        def proc(code, wparam, lparam):
            if code == 0:
                if wparam == 0x0201:  # WM_LBUTTONDOWN
                    ms = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    state["pt"] = (ms.pt.x, ms.pt.y)
                    return 1
                if wparam == 0x0202 and state["pt"]:  # WM_LBUTTONUP
                    state["up"] = True
                    return 1
                if wparam in (0x0204, 0x0205):  # right button: cancel
                    state["cancel"] = True
                    return 1
            return CallNextHookEx(None, code, wparam, lparam)

        hook = SetWindowsHookExW(14, proc, GetModuleHandleW(None), 0)  # WH_MOUSE_LL
        if not hook:
            raise Fail(f"could not install the mouse hook (error {ctypes.get_last_error()})")
        msg = wt.MSG()
        deadline = time.time() + timeout
        try:
            while time.time() < deadline and not state["cancel"]:
                while PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # the hook runs inside this pump
                    pass
                if state["pt"] and state["up"]:
                    break
                if GetAsyncKeyState(0x1B) & 0x8000:  # Esc
                    state["cancel"] = True
                time.sleep(0.01)
        finally:
            UnhookWindowsHookEx(hook)
        if state["cancel"] or not state["pt"]:
            raise Fail("selection cancelled or timed out")
        h = WindowFromPoint(POINT(*state["pt"]))
        wid = self.find_client(h) if h else 0
        if not wid or wid == int(GetShellWindow() or 0):
            raise Fail("clicked on the desktop, not a window")
        return wid

    # ---- pointer
    def pointer(self):
        p = POINT()
        GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def move(self, x, y, duration=0.0):
        if duration > 0:
            sx, sy = self.pointer()
            steps = max(2, int(duration / 0.01))
            for i in range(1, steps + 1):
                SetCursorPos(round(sx + (x - sx) * i / steps), round(sy + (y - sy) * i / steps))
                time.sleep(duration / steps)
        SetCursorPos(int(x), int(y))

    def button(self, name, down=True, up=True):
        fdown, fup = MOUSE_FLAGS[name]
        if down:
            _send(_mouse(fdown))
        if down and up:
            time.sleep(0.03)
        if up:
            _send(_mouse(fup))

    def wheel(self, direction, amount, delay=0.07, check=None):
        flag = MOUSEEVENTF_WHEEL if direction in ("up", "down") else MOUSEEVENTF_HWHEEL
        delta = WHEEL_DELTA if direction in ("up", "right") else -WHEEL_DELTA
        for i in range(amount):
            if check:
                check(i)  # the stop hotkey works in the middle of a long scroll
            _send(_mouse(flag, delta))
            time.sleep(delay)  # a visible scroll, not a jump

    # ---- keyboard
    def type_text(self, text, delay, check=None):
        """KEYEVENTF_UNICODE: independent of the active layout, any character."""
        for i, ch in enumerate(text.replace("\r\n", "\n")):
            if check:
                check(i)  # stop at once on a pause; focus is re-checked every few characters
            if ch == "\n":
                _send(_vk_event(0x0D, False), _vk_event(0x0D, True))
            elif ch == "\t":
                _send(_vk_event(0x09, False), _vk_event(0x09, True))
            elif ch.isdigit() and ch.isascii() and VkKeyScanW(ch) == ord(ch):
                # digits as real key presses: masked fields (prices, phones, dates) often drop the
                # "unicode packet" input but always take what a keyboard sends
                _send(_vk_event(ord(ch), False), _vk_event(ord(ch), True))
            else:
                data = ch.encode("utf-16-le")
                for k in range(0, len(data), 2):  # surrogate pairs go as two units
                    unit = int.from_bytes(data[k:k + 2], "little")
                    _send(_key(0, unit, KEYEVENTF_UNICODE), _key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
            time.sleep(delay)

    def _vks(self, name):
        """Virtual keys for one key name; a character like + ? ! brings the Shift (Ctrl/Alt) it needs."""
        low = name.lower()
        if low in VK:
            return [VK[low]]
        if len(name) == 1:
            if name.isascii() and name.isalnum():
                return [ord(name.upper())]
            r = VkKeyScanW(name)
            if r != -1:
                shift = (r >> 8) & 0xFF
                mods = [vk for bit, vk in ((1, VK_SHIFT), (2, VK_CONTROL), (4, VK_MENU)) if shift & bit]
                return mods + [r & 0xFF]
        raise Fail(f"unknown key name: {name}")

    def paste_text(self, text):
        """Ctrl+V the text through the clipboard; the clipboard's previous text is put back."""
        old = clipboard_text()
        set_clipboard_text(text)
        try:
            self.press_combo(["Control_L", "v"])
            time.sleep(PASTE_SETTLE_S)  # the app reads the clipboard after the key press
        finally:
            if old is not None:
                set_clipboard_text(old)

    def press_combo(self, names, repeat=1, check=None):
        vks = []
        for n in names:
            for vk in self._vks(n):
                if vk not in vks:
                    vks.append(vk)
        for i in range(repeat):
            if check:
                check(i)
            for vk in vks:
                _send(_vk_event(vk, False))
                time.sleep(0.01)
            for vk in reversed(vks):
                _send(_vk_event(vk, True))
                time.sleep(0.01)
            time.sleep(0.03)

    # ---- marker: on Windows the tkinter dialog shows the preview instead
    def marker(self, points):
        return lambda: None

    # ---- for the panel
    def window_image(self, wid):
        """PrintWindow renders the window even when it is covered (not when minimised)."""
        from PIL import Image
        if IsIconic(wid):
            return None
        gdi32 = ctypes.WinDLL("gdi32")
        for name, res, args in (("CreateCompatibleDC", ctypes.c_void_p, [ctypes.c_void_p]),
                                ("CreateCompatibleBitmap", ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]),
                                ("SelectObject", ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p]),
                                ("DeleteObject", wt.BOOL, [ctypes.c_void_p]),
                                ("DeleteDC", wt.BOOL, [ctypes.c_void_p]),
                                ("GetDIBits", ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.UINT,
                                                             ctypes.c_void_p, ctypes.c_void_p, wt.UINT])):
            _fn(gdi32, name, res, *args)
        GetDC = _fn(user32, "GetDC", ctypes.c_void_p, wt.HWND)
        ReleaseDC = _fn(user32, "ReleaseDC", ctypes.c_int, wt.HWND, ctypes.c_void_p)
        PrintWindow = _fn(user32, "PrintWindow", wt.BOOL, wt.HWND, ctypes.c_void_p, wt.UINT)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                        ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                        ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                        ("biClrImportant", wt.DWORD)]

        wr = RECT()
        GetWindowRect(wid, ctypes.byref(wr))
        w, h = wr.right - wr.left, wr.bottom - wr.top
        if w <= 0 or h <= 0:
            return None
        screen_dc = GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen_dc)
        bmp = gdi32.CreateCompatibleBitmap(screen_dc, w, h)
        old = gdi32.SelectObject(mem, bmp)
        try:
            if not PrintWindow(wid, mem, 2):  # PW_RENDERFULLCONTENT: works for GPU-drawn windows too
                return None
            bi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(w * h * 4)
            if not gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0):
                return None
        finally:
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            ReleaseDC(None, screen_dc)
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
        r = self._rect(wid)  # drop the invisible resize borders
        return img.crop((r["x"] - wr.left, r["y"] - wr.top, r["x"] - wr.left + r["w"], r["y"] - wr.top + r["h"]))

    def flash(self, rect, seconds=1.2):
        return False  # no on-screen frame on Windows yet; the panel shows the preview instead
