"""Native "Allow / Deny" dialog shown to the person at the machine before screenctl acts.

Fails closed: if no dialog can be shown, or nobody answers in time, the answer is "deny".
"Deny" is the default button everywhere, so a stray Enter (including one the agent
itself might send) never approves anything.
"""

import base64
import io
import os
import shutil
import subprocess
import sys

from sc_i18n import T


def _allow():
    return T("Allow", "Разрешить")


def _deny():
    return T("Deny", "Отклонить")


def _has_tk():
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        return False
    try:
        import tkinter  # noqa: F401
        return True
    except Exception:
        return False


def available():
    if _has_tk():
        return "tkinter"
    if sys.platform == "win32":
        return "MessageBox"
    for tool in ("zenity", "kdialog", "xmessage"):
        if shutil.which(tool):
            return tool
    return None


def ask(title, text, preview=None, timeout=120, hint=None):
    """Returns (approved, method). `preview` is a PIL image or None.

    While the dialog is up, injected (synthetic) mouse and keyboard input is dropped on
    Windows and noticed on Linux/X11, so only a real person can approve.
    """
    import sc_guard
    with sc_guard.block_injected_input() as guard:
        if not guard.ok:  # fail closed: without the guard a synthetic click could press "Allow"
            return False, "input guard could not start"
        approved, method = _ask(title, text, preview, timeout, hint)
        if approved and guard.injected():
            return False, f"{method} (synthetic input while the dialog was open)"
        return approved, method


def _ask(title, text, preview, timeout, hint):
    method = available()
    try:
        if method == "tkinter":
            return _tk(title, text, preview, timeout, hint), method
        if method == "MessageBox":
            return _msgbox(title, text, timeout), method
        if method == "zenity":
            return _run(["zenity", "--question", "--no-markup", "--default-cancel", "--modal",
                         "--title", title, "--text", text + _hint_text(preview),
                         "--ok-label", _allow(), "--cancel-label", _deny(),
                         "--width", "560", "--timeout", str(timeout)], timeout), method
        if method == "kdialog":
            return _run(["kdialog", "--title", title, "--yes-label", _allow(), "--no-label", _deny(),
                         "--warningyesno", text + _hint_text(preview)], timeout), method
        if method == "xmessage":
            return _run(["xmessage", "-center", "-buttons", f"{_deny()}:1,{_allow()}:0",
                         "-default", _deny(), "-timeout", str(timeout), text], timeout), method
    except Exception as e:  # a broken dialog must never turn into an approval
        print(f"screenctl: confirmation dialog failed: {e}", file=sys.stderr)
        return False, f"{method} (error)"
    return False, "no dialog available"


def _hint_text(preview):
    return (T("\n\nThe place of the action is outlined on the screen in red.",
             "\n\nМесто действия обведено на экране красной рамкой.") if preview is not None else "")


def _run(cmd, timeout):
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=timeout + 5).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def _msgbox(title, text, timeout):
    import ctypes
    from ctypes import wintypes as wt
    user32 = ctypes.WinDLL("user32")
    # YESNO | ICONWARNING | DEFBUTTON2 | SYSTEMMODAL | SETFOREGROUND | TOPMOST
    flags = 0x4 | 0x30 | 0x100 | 0x1000 | 0x10000 | 0x40000
    text = text + T("\n\n\"Yes\" — allow, \"No\" — deny.", "\n\n«Да» — разрешить, «Нет» — отклонить.")
    try:
        f = user32.MessageBoxTimeoutW  # undocumented but present since XP; gives us the timeout
        f.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT, wt.WORD, wt.DWORD]
        f.restype = ctypes.c_int
        r = f(None, text, title, flags, 0, timeout * 1000)
    except AttributeError:
        f = user32.MessageBoxW
        f.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
        f.restype = ctypes.c_int
        r = f(None, text, title, flags)
    return r == 6  # IDYES; timeout returns 32000


def _tk(title, text, preview, timeout, hint):
    import tkinter as tk

    result = {"ok": False}
    root = tk.Tk()
    root.title(title)
    root.attributes("-topmost", True)
    root.resizable(False, False)
    frm = tk.Frame(root, padx=16, pady=12)
    frm.pack(fill="both")
    tk.Label(frm, text=title, font=("TkDefaultFont", 12, "bold"), fg="#b00020").pack(anchor="w")
    tk.Label(frm, text=text, justify="left", anchor="w", wraplength=620,
             font=("TkDefaultFont", 11)).pack(anchor="w", pady=(6, 0))
    if preview is not None:
        try:
            buf = io.BytesIO()
            preview.save(buf, "PNG")
            img = tk.PhotoImage(data=base64.b64encode(buf.getvalue()))
            lbl = tk.Label(frm, image=img, bd=1, relief="solid")
            lbl.image = img
            lbl.pack(pady=(10, 0))
            tk.Label(frm, text=T("The place of the action is marked in red.", "Красным отмечено место действия на экране."),
                     fg="#555").pack(anchor="w")
        except Exception:
            pass
    left = tk.StringVar()
    tk.Label(frm, textvariable=left, fg="#555").pack(anchor="w", pady=(8, 0))
    btns = tk.Frame(frm)
    btns.pack(anchor="e", pady=(8, 0))

    def done(ok):
        result["ok"] = ok
        root.destroy()

    allow = tk.Button(btns, text=_allow(), width=14, command=lambda: done(True))
    deny = tk.Button(btns, text=_deny() + " (Esc)", width=16, command=lambda: done(False))
    allow.pack(side="left", padx=4)
    deny.pack(side="left", padx=4)
    root.bind("<Escape>", lambda _e: done(False))
    root.protocol("WM_DELETE_WINDOW", lambda: done(False))

    remaining = [timeout]

    def tick():
        if remaining[0] <= 0:
            done(False)
            return
        left.set(T(f"No answer means deny in {remaining[0]} s.", f"Без ответа будет отклонено через {remaining[0]} с."))
        remaining[0] -= 1
        root.after(1000, tick)

    tick()
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    if hint:  # centre on the monitor the action happens on, so the user sees both
        mx, my, mw, mh = hint
        root.geometry(f"+{mx + max(0, (mw - w) // 2)}+{my + max(0, (mh - h) // 3)}")
    root.lift()
    root.focus_force()
    deny.focus_set()
    root.mainloop()
    return result["ok"]
