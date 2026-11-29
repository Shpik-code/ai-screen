"""While a permission request is on the screen, only a real person may answer it.

Windows: low-level mouse and keyboard hooks drop every *injected* event (SendInput,
mouse_event, keybd_event: what screenctl and any other program use), so no agent
can click "Allow" or press Enter/Alt+Y for the user. Physical input passes untouched.
The hooks run on a thread of their own with its own message loop.

Linux/X11: no client can swallow another client's input, but XInput2 tells where every
event came from. Synthetic input (xdotool, python-xlib, screenctl itself) goes through
the XTEST extension and arrives from the "Virtual core XTEST pointer/keyboard" devices.
A watcher thread listens to raw events on the root window; if any synthetic click, key
or pointer move happens while the request is open, `injected()` says so and the answer
is turned into "deny". Fails closed: without XInput2 2.1+ the guard is not `ok`.
"""

import select
import struct
import sys
import threading

LLMHF_INJECTED = 0x01
LLKHF_INJECTED = 0x10
WH_KEYBOARD_LL, WH_MOUSE_LL, WM_QUIT = 13, 14, 0x0012
SYNC_TIMEOUT_S = 1.0  # how long injected() waits for the watcher before assuming the worst
POLL_S = 0.05


class InjectedInputBlocker:
    """Windows: drops synthetic input. Linux/X11: notices it (see `injected`)."""

    def __init__(self):
        self.impl = _WinHooks() if sys.platform == "win32" else _X11Watch()

    def start(self):
        self.impl.start()
        return self

    @property
    def ok(self):
        """Is it safe to show an Allow button? Only with the guard running (fail closed)."""
        return self.impl.ok

    def injected(self):
        """Did synthetic input reach the screen since start()? An approval given then is not trusted."""
        return self.impl.injected()

    def stop(self):
        self.impl.stop()

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.stop()


class _WinHooks:
    def __init__(self):
        self.thread = None
        self.tid = None
        self.active = False

    def start(self):
        if self.thread is not None:
            return
        ready = threading.Event()
        self.thread = threading.Thread(target=self._loop, args=(ready,), daemon=True)
        self.thread.start()
        ready.wait(2)

    @property
    def ok(self):
        return self.active and self.thread is not None and self.thread.is_alive()

    def injected(self):
        return not self.ok  # injected events never get through while the hooks run

    def stop(self):
        if self.thread is None:
            return
        if self.tid:
            import ctypes
            ctypes.WinDLL("user32").PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
        self.thread.join(2)
        self.thread, self.tid, self.active = None, None, False

    def _loop(self, ready):
        import ctypes
        from ctypes import wintypes as wt
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32")
        u32.SetWindowsHookExW.restype = ctypes.c_void_p
        u32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
        u32.CallNextHookEx.restype = LRESULT
        u32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
        u32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        u32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        k32.GetModuleHandleW.restype = wt.HMODULE
        k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]

        class MSLL(ctypes.Structure):
            _fields_ = [("x", wt.LONG), ("y", wt.LONG), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                        ("time", wt.DWORD), ("extra", ctypes.c_size_t)]

        class KBDLL(ctypes.Structure):
            _fields_ = [("vk", wt.DWORD), ("scan", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                        ("extra", ctypes.c_size_t)]

        @HOOKPROC
        def mouse(code, wparam, lparam):
            if code == 0 and ctypes.cast(lparam, ctypes.POINTER(MSLL)).contents.flags & LLMHF_INJECTED:
                return 1  # swallowed: not from a real mouse
            return u32.CallNextHookEx(None, code, wparam, lparam)

        @HOOKPROC
        def keyboard(code, wparam, lparam):
            if code == 0 and ctypes.cast(lparam, ctypes.POINTER(KBDLL)).contents.flags & LLKHF_INJECTED:
                return 1
            return u32.CallNextHookEx(None, code, wparam, lparam)

        self.tid = k32.GetCurrentThreadId()
        mod = k32.GetModuleHandleW(None)
        hm = u32.SetWindowsHookExW(WH_MOUSE_LL, mouse, mod, 0)
        hk = u32.SetWindowsHookExW(WH_KEYBOARD_LL, keyboard, mod, 0)
        self.active = bool(hm and hk)
        ready.set()
        msg = wt.MSG()
        try:
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            for h in (hm, hk):
                if h:
                    u32.UnhookWindowsHookEx(h)


def raw_source(data):
    """(deviceid, sourceid) of an XI2 raw event; python-xlib leaves raw events unparsed (bytes)."""
    if hasattr(data, "sourceid"):
        return data.deviceid, data.sourceid
    raw = bytes(data[:12])
    if len(raw) < 12:
        return None, None
    deviceid, _time, _detail, sourceid = struct.unpack("=HIIH", raw)
    return deviceid, sourceid


def xtest_devices(devices):
    """Ids of the virtual XTEST devices among XIQueryDevice results."""
    ids = set()
    for d in devices:
        name = d.name.decode("utf-8", "replace") if isinstance(d.name, bytes) else str(d.name)
        if "XTEST" in name.upper():
            ids.add(d.deviceid)
    return ids


class _X11Watch:
    def __init__(self):
        self.thread = None
        self.active = False
        self.seen = False
        self.stopping = threading.Event()
        self.sync_req = threading.Event()
        self.sync_done = threading.Event()

    def start(self):
        if self.thread is not None:
            return
        ready = threading.Event()
        self.thread = threading.Thread(target=self._loop, args=(ready,), daemon=True)
        self.thread.start()
        ready.wait(3)

    @property
    def ok(self):
        return self.active and self.thread is not None and self.thread.is_alive()

    def injected(self):
        """Ask the watcher to round-trip the X server and read every event up to this moment."""
        if not self.ok:
            return True
        self.sync_done.clear()
        self.sync_req.set()
        if not self.sync_done.wait(SYNC_TIMEOUT_S):
            return True
        return self.seen

    def stop(self):
        if self.thread is None:
            return
        self.stopping.set()
        self.thread.join(2)
        self.thread, self.active = None, False

    @staticmethod
    def _open():
        from Xlib import display as xdisplay
        from Xlib.ext import xinput
        d = xdisplay.Display()
        try:
            if not d.has_extension("XInputExtension"):
                raise RuntimeError("the X server has no XInput extension")
            # python-xlib's xinput_query_version() always announces 2.0; announce 2.2 ourselves,
            # because from 2.1 on raw events reach the root window even while another client grabs input
            ver = xinput.XIQueryVersion(display=d.display, opcode=d.display.get_extension_major(xinput.extname),
                                        major_version=2, minor_version=2)
            if (ver.major_version, ver.minor_version) < (2, 1):
                raise RuntimeError("XInput 2.1 or newer is needed")
            ids = xtest_devices(d.xinput_query_device(xinput.AllDevices).devices)
            mask = (xinput.RawKeyPressMask | xinput.RawKeyReleaseMask | xinput.RawButtonPressMask
                    | xinput.RawButtonReleaseMask | xinput.RawMotionMask)
            d.screen().root.xinput_select_events([(xinput.AllDevices, mask)])
            d.sync()
        except Exception:
            d.close()
            raise
        return d, ids

    def _drain(self, d, ids):
        from Xlib.ext import ge
        while d.pending_events():
            ev = d.next_event()
            if ev.type != ge.GenericEventCode:
                continue
            dev, src = raw_source(ev.data)
            if dev in ids or src in ids:
                self.seen = True

    def _loop(self, ready):
        try:
            d, ids = self._open()
        except Exception as e:  # no X server, no python-xlib, no XInput2: fail closed
            print(f"screenctl: input guard unavailable: {e}", file=sys.stderr)
            ready.set()
            return
        self.active = True  # no XTEST devices at all means nothing can be injected through XTEST
        ready.set()
        try:
            fd = d.fileno()
            while not self.stopping.is_set():
                select.select([fd], [], [], POLL_S)
                if self.sync_req.is_set():
                    self.sync_req.clear()
                    d.sync()  # the server has now sent every event generated before this call
                    self._drain(d, ids)
                    self.sync_done.set()
                else:
                    self._drain(d, ids)
        finally:
            self.active = False
            d.close()


def block_injected_input():
    return InjectedInputBlocker()
