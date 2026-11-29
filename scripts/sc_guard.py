"""While a permission request is on the screen, only a real person may answer it.

Windows: low-level mouse and keyboard hooks drop every *injected* event (SendInput,
mouse_event, keybd_event — what screenctl and any other program use), so no agent
can click "Allow" or press Enter/Alt+Y for the user. Physical input passes untouched.
The hooks run on a thread of their own with its own message loop.

Linux/X11: no equivalent without root (XTEST events are indistinguishable for clients);
there the gate's "a request is open" marker makes screenctl refuse input instead.
"""

import sys
import threading

LLMHF_INJECTED = 0x01
LLKHF_INJECTED = 0x10
WH_KEYBOARD_LL, WH_MOUSE_LL, WM_QUIT = 13, 14, 0x0012


class InjectedInputBlocker:
    def __init__(self):
        self.thread = None
        self.tid = None
        self.active = False

    def start(self):
        if sys.platform != "win32" or self.thread is not None:
            return self
        ready = threading.Event()
        self.thread = threading.Thread(target=self._loop, args=(ready,), daemon=True)
        self.thread.start()
        ready.wait(2)
        return self

    @property
    def ok(self):
        """Is it safe to show an Allow button? Windows: only with both hooks in place (fail closed)."""
        return sys.platform != "win32" or (self.active and self.thread is not None and self.thread.is_alive())

    def stop(self):
        if self.thread is None:
            return
        if self.tid:
            import ctypes
            ctypes.WinDLL("user32").PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
        self.thread.join(2)
        self.thread, self.tid, self.active = None, None, False

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.stop()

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


def block_injected_input():
    return InjectedInputBlocker()
