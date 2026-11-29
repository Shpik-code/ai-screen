"""Windows UI Automation, read-only, pure ctypes (no comtypes).

Lets the agent see a window as text: the visible controls with their names, roles,
states and screen rectangles, in one cross-process round trip
(FindAllBuildCache with everything cached). Nothing here moves the mouse, presses
keys or changes focus.

Public API (see sc_perceive for the matching / formatting on top of it):
    available() -> bool
    elements(hwnd, timeout_s=1.5, include_offscreen=False, max_items=2000) -> list[dict]
    element_at(x, y) -> dict | None
    focused() -> dict | None

Element dict: name, role, x, y, w, h (physical screen px), enabled, focused,
value (None for password fields and when absent), password, aid (AutomationId).
element_at() also returns pid and hwnd (the root window under the point).
"""

import ctypes
import sys
import threading
import time
from ctypes import wintypes as wt

if sys.platform != "win32":  # importable everywhere, usable only on Windows
    raise ImportError("sc_uia_win is Windows-only")

ole32 = ctypes.WinDLL("ole32")
oleaut32 = ctypes.WinDLL("oleaut32")
user32 = ctypes.WinDLL("user32", use_last_error=True)

HR = ctypes.HRESULT
PP = ctypes.POINTER(ctypes.c_void_p)


def _dpi_aware():
    """Rectangles must be physical pixels, like the rest of screenctl. No-op when already set."""
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass


_dpi_aware()


class GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]

    def __init__(self, s=None):
        super().__init__()
        if s:
            ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(self))


class VARIANT(ctypes.Structure):  # 24 bytes on x64, 16 on x86; the union part is read as raw ints
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("val", ctypes.c_void_p), ("val2", ctypes.c_void_p)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
oleaut32.SysFreeString.restype = None
oleaut32.VariantClear.argtypes = [ctypes.POINTER(VARIANT)]
oleaut32.VariantClear.restype = ctypes.c_long
ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
ole32.CoInitializeEx.restype = ctypes.c_long
ole32.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, PP]
ole32.CoCreateInstance.restype = ctypes.c_long

for _name, _res, _args in (
        ("GetWindow", wt.HWND, [wt.HWND, wt.UINT]),
        ("GetAncestor", wt.HWND, [wt.HWND, wt.UINT]),
        ("WindowFromPoint", wt.HWND, [POINT]),
        ("IsWindowVisible", wt.BOOL, [wt.HWND]),
        ("IsWindow", wt.BOOL, [wt.HWND]),
        ("GetClassNameW", ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int]),
        ("GetWindowThreadProcessId", wt.DWORD, [wt.HWND, ctypes.POINTER(wt.DWORD)]),
        ("GetWindowRect", wt.BOOL, [wt.HWND, ctypes.POINTER(RECT)]),
        ("GetForegroundWindow", wt.HWND, []),
        ("EnumWindows", wt.BOOL, [ctypes.c_void_p, wt.LPARAM])):
    _f = getattr(user32, _name)
    _f.restype, _f.argtypes = _res, _args

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
GW_OWNER, GA_ROOT = 4, 2

CLSID_CUIAutomation8 = GUID("{e22ad333-b25f-460c-83d0-0581107395c9}")
CLSID_CUIAutomation = GUID("{ff48dba4-60ef-4201-aa87-54103eef594e}")
IID_IUIAutomation = GUID("{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}")
IID_IUIAutomation2 = GUID("{34723aff-0c9d-49d0-9896-7ab52df8cd8a}")
IID_IAccessible = GUID("{618736e0-3c3d-11cf-810c-00aa00389b71}")

# IUIAutomation vtable slots
UIA_ElementFromHandle, UIA_ElementFromPointBuildCache, UIA_GetFocusedElementBuildCache = 6, 11, 12
UIA_CreateCacheRequest, UIA_CreatePropertyCondition, UIA_CreateAndCondition = 20, 23, 25
UIA2_put_AutoSetFocus, UIA2_put_ConnectionTimeout, UIA2_put_TransactionTimeout = 59, 61, 63
# IUIAutomationCacheRequest
CR_AddProperty, CR_put_ElementMode = 3, 11
# IUIAutomationElement
EL_FindAllBuildCache, EL_GetCachedPropertyValue = 8, 12
EL_CachedControlType, EL_CachedName, EL_CachedIsEnabled, EL_CachedBoundingRect = 53, 55, 60, 75
# IUIAutomationElementArray
ARR_Length, ARR_Get = 3, 4

P_RECT, P_PID, P_CTYPE, P_NAME, P_FOCUS, P_ENABLED, P_AID = 30001, 30002, 30003, 30005, 30008, 30010, 30011
P_ISCONTROL, P_ISPASSWORD, P_OFFSCREEN, P_VALUE = 30016, 30019, 30022, 30045
TS_DESC = 4
VT_I4, VT_BSTR, VT_BOOL = 3, 8, 11

ROLES = {50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link",
         50006: "image", 50007: "listitem", 50008: "list", 50009: "menu", 50010: "menubar", 50011: "menuitem",
         50012: "progressbar", 50013: "radiobutton", 50014: "scrollbar", 50015: "slider", 50016: "spinner",
         50017: "statusbar", 50018: "tab", 50019: "tabitem", 50020: "text", 50021: "toolbar", 50022: "tooltip",
         50023: "tree", 50024: "treeitem", 50025: "custom", 50026: "group", 50027: "thumb", 50028: "grid",
         50029: "dataitem", 50030: "document", 50031: "splitbutton", 50032: "window", 50033: "pane",
         50034: "header", 50035: "headeritem", 50036: "table", 50037: "titlebar", 50038: "separator",
         50039: "semanticzoom", 50040: "appbar"}
# containers that say nothing without a name; `document` is kept even unnamed (a page)
NOISE_IF_UNNAMED = {"pane", "group", "custom", "text", "image", "list", "tree", "table", "grid", "toolbar",
                    "menubar", "menu", "tab", "statusbar", "header", "window", "titlebar", "scrollbar",
                    "semanticzoom", "appbar", "calendar"}
ALWAYS_NOISE = {"separator", "thumb"}
# Chromium (Chrome, Edge, Yandex = Chrome_Yandex_WidgetWin_1, Electron) and Firefox build their
# tree only for an accessibility client
WAKE_CLASSES = ("Chrome_", "MozillaWindowClass")


def _call(ptr, index, restype, *argtypes):
    """Callable for vtable slot `index` of the COM object at `ptr`."""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    f = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return lambda *a: f(ptr, *a)


def _release(p):
    if p:
        try:
            _call(p, 2, ctypes.c_ulong)()
        except OSError:
            pass


def _class_name(h):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, buf, 256)
    return buf.value


def _pid_of(h):
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return pid.value


def _variant_value(v):
    """Python value of a VARIANT holding an int, a bool or a string; None otherwise."""
    if v.vt == VT_BSTR:
        return ctypes.wstring_at(v.val) if v.val else ""
    if v.vt == VT_BOOL:
        return bool((v.val or 0) & 0xFFFF)
    if v.vt == VT_I4:
        n = (v.val or 0) & 0xFFFFFFFF
        return n - (1 << 32) if n & 0x80000000 else n
    return None


class _UIA:
    """One automation object per process; COM is initialised per calling thread."""

    def __init__(self):
        self._tls = threading.local()
        self._com_init()
        self.p = None
        for clsid in (CLSID_CUIAutomation8, CLSID_CUIAutomation):
            out = ctypes.c_void_p()
            hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(IID_IUIAutomation),
                                        ctypes.byref(out))
            if hr >= 0 and out.value:
                self.p = out.value
                break
        if not self.p:
            raise OSError("UI Automation is not available (CoCreateInstance failed)")
        self._limit_timeouts()
        self.cache = self._cache_request((P_RECT, P_CTYPE, P_NAME, P_ENABLED, P_AID, P_FOCUS, P_VALUE,
                                          P_ISPASSWORD, P_PID))
        self.cond_visible = self._and(self._bool_cond(P_OFFSCREEN, False), self._bool_cond(P_ISCONTROL, True))
        self.cond_control = self._bool_cond(P_ISCONTROL, True)
        self.woken = {}  # hwnd -> time it was woken (Chromium/Firefox)
        self.lock = threading.Lock()

    def _com_init(self):
        if not getattr(self._tls, "done", False):
            ole32.CoInitializeEx(None, 0)  # MTA; RPC_E_CHANGED_MODE on an STA thread is fine too
            self._tls.done = True

    def m(self, idx, *types):
        return _call(self.p, idx, HR, *types)

    def _limit_timeouts(self):
        """A hung or slow provider must not freeze the agent: cap its calls (IUIAutomation2)."""
        p2 = ctypes.c_void_p()
        try:
            _call(self.p, 0, HR, ctypes.c_void_p, PP)(ctypes.byref(IID_IUIAutomation2), ctypes.byref(p2))
        except OSError:
            return
        try:
            _call(p2.value, UIA2_put_AutoSetFocus, HR, wt.BOOL)(False)
            _call(p2.value, UIA2_put_ConnectionTimeout, HR, wt.DWORD)(1500)
            _call(p2.value, UIA2_put_TransactionTimeout, HR, wt.DWORD)(2000)
        except OSError:
            pass
        finally:
            _release(p2.value)

    def _cache_request(self, props):
        cr = ctypes.c_void_p()
        self.m(UIA_CreateCacheRequest, PP)(ctypes.byref(cr))
        add = _call(cr.value, CR_AddProperty, HR, ctypes.c_int)
        for prop in props:
            add(prop)
        _call(cr.value, CR_put_ElementMode, HR, ctypes.c_int)(0)  # AutomationElementMode_None: cached props only
        return cr.value

    def _bool_cond(self, prop, value):
        v = VARIANT()
        v.vt = VT_BOOL
        v.val = 0xFFFF if value else 0  # VARIANT_TRUE = -1 (low word)
        out = ctypes.c_void_p()
        self.m(UIA_CreatePropertyCondition, ctypes.c_int, VARIANT, PP)(prop, v, ctypes.byref(out))
        return out.value

    def _and(self, a, b):
        out = ctypes.c_void_p()
        self.m(UIA_CreateAndCondition, ctypes.c_void_p, ctypes.c_void_p, PP)(a, b, ctypes.byref(out))
        return out.value

    # ---- reading one cached element
    def _cached(self, e, prop):
        v = VARIANT()
        try:
            _call(e, EL_GetCachedPropertyValue, HR, ctypes.c_int, ctypes.POINTER(VARIANT))(prop, ctypes.byref(v))
            return _variant_value(v)
        except OSError:
            return None
        finally:
            oleaut32.VariantClear(ctypes.byref(v))

    def read(self, e):
        ct = ctypes.c_int()
        _call(e, EL_CachedControlType, HR, ctypes.POINTER(ctypes.c_int))(ctypes.byref(ct))
        r = RECT()
        _call(e, EL_CachedBoundingRect, HR, ctypes.POINTER(RECT))(ctypes.byref(r))
        en = wt.BOOL()
        _call(e, EL_CachedIsEnabled, HR, ctypes.POINTER(wt.BOOL))(ctypes.byref(en))
        b = ctypes.c_void_p()
        _call(e, EL_CachedName, HR, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(b))
        name = ""
        if b.value:
            name = ctypes.wstring_at(b.value)
            oleaut32.SysFreeString(b.value)
        password = bool(self._cached(e, P_ISPASSWORD))
        value = None
        if not password:  # never read what is in a password field
            v = self._cached(e, P_VALUE)
            value = v if isinstance(v, str) and v != "" else None
        return {"name": " ".join(name.split()), "role": ROLES.get(ct.value, f"type{ct.value}"),
                "x": r.left, "y": r.top, "w": r.right - r.left, "h": r.bottom - r.top,
                "enabled": bool(en.value), "focused": bool(self._cached(e, P_FOCUS)),
                "value": value, "password": password, "aid": self._cached(e, P_AID) or "",
                "_pid": self._cached(e, P_PID)}

    # ---- one window
    def snapshot(self, hwnd, include_offscreen=False, max_items=2000):
        self._com_init()
        root = ctypes.c_void_p()
        self.m(UIA_ElementFromHandle, ctypes.c_void_p, PP)(hwnd, ctypes.byref(root))
        if not root.value:
            return []
        arr = ctypes.c_void_p()
        out = []
        try:
            cond = self.cond_control if include_offscreen else self.cond_visible
            _call(root.value, EL_FindAllBuildCache, HR, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, PP)(
                TS_DESC, cond, self.cache, ctypes.byref(arr))
            if not arr.value:
                return []
            n = ctypes.c_int()
            _call(arr.value, ARR_Length, HR, ctypes.POINTER(ctypes.c_int))(ctypes.byref(n))
            get = _call(arr.value, ARR_Get, HR, ctypes.c_int, PP)
            for i in range(n.value):
                e = ctypes.c_void_p()
                try:
                    get(i, ctypes.byref(e))
                    d = self.read(e.value)
                except OSError:
                    continue
                finally:
                    _release(e.value)
                if _keep(d):
                    out.append(d)
                    if len(out) >= max_items:
                        break
        finally:
            _release(arr.value)
            _release(root.value)
        return out

    def wake(self, hwnd):
        """Chromium/Electron/Firefox build their accessibility tree only once an MSAA client
        shows up: AccessibleObjectFromWindow(OBJID_CLIENT) + get_accChildCount turns it on."""
        self.woken[hwnd] = time.time()
        try:
            oleacc = ctypes.WinDLL("oleacc")
        except OSError:
            return
        acc = ctypes.c_void_p()
        hr = oleacc.AccessibleObjectFromWindow(wt.HWND(hwnd), ctypes.c_long(-4), ctypes.byref(IID_IAccessible),
                                               ctypes.byref(acc))
        if hr < 0 or not acc.value:
            return
        try:
            n = ctypes.c_long()
            _call(acc.value, 8, HR, ctypes.POINTER(ctypes.c_long))(ctypes.byref(n))  # get_accChildCount
        except OSError:
            pass
        finally:
            _release(acc.value)

    def snapshot_warm(self, hwnd, timeout_s, include_offscreen, max_items):
        els = self.snapshot(hwnd, include_offscreen, max_items)
        if hwnd in self.woken or not _class_name(hwnd).startswith(WAKE_CLASSES):
            return els
        if len(els) >= 15 and any(d["role"] == "document" for d in els):
            self.woken[hwnd] = time.time()  # accessibility is already on (it stays on once woken)
            return els
        self.wake(hwnd)
        deadline = time.time() + max(0.0, timeout_s)
        time.sleep(0.12)
        nxt = self.snapshot(hwnd, include_offscreen, max_items)
        if len(nxt) <= len(els) + 3:  # the tree was already there
            return nxt if len(nxt) >= len(els) else els
        stable = 0
        while time.time() < deadline and stable < 2:  # still growing: wait until the count settles
            time.sleep(0.1)
            again = self.snapshot(hwnd, include_offscreen, max_items)
            stable = stable + 1 if len(again) == len(nxt) else 0
            nxt = again
        return nxt


def _keep(d):
    if d["w"] <= 0 or d["h"] <= 0 or d["role"] in ALWAYS_NOISE:
        return False
    return bool(d["name"] or d["value"] or d["role"] not in NOISE_IF_UNNAMED)


def _public(d):
    return {k: v for k, v in d.items() if not k.startswith("_")}


_uia = None
_uia_error = None


def _get():
    global _uia, _uia_error
    if _uia is None and _uia_error is None:
        try:
            _uia = _UIA()
        except OSError as e:
            _uia_error = e
    if _uia is None:
        raise OSError(f"UI Automation unavailable: {_uia_error}")
    return _uia


def available():
    try:
        _get()
        return True
    except OSError:
        return False


def _owned_popups(hwnd):
    """Visible top-level windows of the same process that belong to hwnd: owned windows
    (dropdowns, dialogs, Chromium popups) and the process's open menus (#32768)."""
    pid = _pid_of(hwnd)
    found = []

    @WNDENUMPROC
    def cb(h, _lp):
        if h and h != hwnd and user32.IsWindowVisible(h) and _pid_of(h) == pid:
            owner, depth = h, 0
            while depth < 8:
                owner = user32.GetWindow(owner, GW_OWNER)
                if not owner:
                    break
                if owner == hwnd:
                    found.append(int(h))
                    return True
                depth += 1
            if _class_name(h) == "#32768" and _overlaps(h, hwnd):  # an unowned menu: only next to the target
                found.append(int(h))
        return True

    user32.EnumWindows(cb, 0)
    return found


def _overlaps(a, b, margin=40):
    ra, rb = wt.RECT(), wt.RECT()
    if not (user32.GetWindowRect(a, ctypes.byref(ra)) and user32.GetWindowRect(b, ctypes.byref(rb))):
        return False
    return (ra.left < rb.right + margin and rb.left - margin < ra.right
            and ra.top < rb.bottom + margin and rb.top - margin < ra.bottom)


def elements(hwnd, timeout_s=1.5, include_offscreen=False, max_items=2000):
    """Visible controls of window `hwnd` and of its popups/menus, topmost popups first."""
    hwnd = int(hwnd)
    if not user32.IsWindow(hwnd):
        raise OSError(f"no window 0x{hwnd:x}")
    u = _get()
    out = []
    with u.lock:
        for h in _owned_popups(hwnd) + [hwnd]:
            left = max_items - len(out)
            if left <= 0:
                break
            try:
                part = u.snapshot_warm(h, timeout_s if h == hwnd else min(timeout_s, 0.5), include_offscreen, left)
            except OSError:
                if h == hwnd:
                    raise
                continue
            out.extend(_public(d) for d in part)
    return out


def element_at(x, y):
    """What is really under a screen point (to check that no popup covers the target)."""
    u = _get()
    with u.lock:
        u._com_init()
        e = ctypes.c_void_p()
        try:
            u.m(UIA_ElementFromPointBuildCache, POINT, ctypes.c_void_p, PP)(POINT(int(x), int(y)), u.cache,
                                                                              ctypes.byref(e))
        except OSError:
            return None
        if not e.value:
            return None
        try:
            d = u.read(e.value)
        except OSError:
            return None
        finally:
            _release(e.value)
    h = user32.WindowFromPoint(POINT(int(x), int(y)))
    root = user32.GetAncestor(h, GA_ROOT) if h else None
    out = _public(d)
    out["hwnd"] = int(root or 0)
    out["pid"] = d.get("_pid") or (_pid_of(root) if root else 0)
    return out


def focused():
    """The element that has keyboard focus right now (any window)."""
    u = _get()
    with u.lock:
        u._com_init()
        e = ctypes.c_void_p()
        try:
            u.m(UIA_GetFocusedElementBuildCache, ctypes.c_void_p, PP)(u.cache, ctypes.byref(e))
        except OSError:
            return None
        if not e.value:
            return None
        try:
            d = u.read(e.value)
        except OSError:
            return None
        finally:
            _release(e.value)
    out = _public(d)
    out["pid"] = d.get("_pid") or 0
    return out
