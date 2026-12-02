"""ai-screen as a desktop application: a native window around the panel, no browser.

Linux: GTK 3 + WebKit2GTK through PyGObject (python3-gi, gir1.2-webkit2-4.1).
Windows: pywebview on Edge WebView2 (`pip install pywebview`; WebView2 ships with Windows 10/11).
Neither available: the panel opens as an app-mode browser window instead.

The panel server runs inside this process and the login token never leaves it, so
nothing else on the machine (an agent included) can drive the panel.
"""

import os
import sys

from sc_i18n import T

HERE = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(os.path.dirname(HERE), "assets", "ai-screen.png")
# WinForms (pywebview on Windows) loads the window icon with System.Drawing.Icon, which takes .ico only
ICON_ICO = os.path.join(os.path.dirname(HERE), "assets", "ai-screen.ico")
APP_ID = "io.github.shpikcode.aiscreen"
TITLE = "ai-screen"


def available():
    """Can the in-process app window be shown here (pywebview on Windows, GTK + WebKit on Linux)?"""
    import importlib.util
    return bool(importlib.util.find_spec("webview" if sys.platform == "win32" else "gi"))


def run(core, agent=False):
    """One app per user: a second start (menu, or screenctl asking) leaves the running one in charge.

    agent=True: started for an agent's permission request. Such a window closes itself once the
    agent is finished (done, the stop hotkey, idle timeout, or the request was denied), unless the
    user opened the app from the menu in the meantime.

    There is deliberately no browser fallback: a browser is started with the login link on its
    command line, which any process (an agent included) can read and use to answer requests.
    """
    import sc_overlay
    os.makedirs(core.STATE_DIR, exist_ok=True)
    lock = open(os.path.join(core.STATE_DIR, "app.lock"), "a+")
    if not sc_overlay._try_lock(lock):
        lock.close()
        with open(os.path.join(core.STATE_DIR, "app.raise"), "w") as f:  # ask the running app to come forward
            f.write("agent" if agent else "user")
        return
    try:
        _run(core, AutoClose(core, agent))
    finally:
        sc_overlay._unlock(lock)


class AutoClose:
    """Decides when a window opened for an agent should go away: the agent's session is over."""

    QUIET_S = 3.0  # the gap between an answer and the agent's next command must not close the window

    def __init__(self, core, agent):
        self.core, self.enabled = core, agent
        self.seen_request = False
        self.over_since = None

    def user_opened(self):
        self.enabled = False  # the user wants this window: never close it by ourselves

    def session_over(self, pending, now):
        if pending:
            return False
        st = self.core.load_state()
        g = st.get("grant") or {}
        if g.get("until", 0) > now or st.get("active_until", 0) > now:
            return False
        return True

    def should_close(self, pending, now=None):
        if not self.enabled:
            return False
        import time
        now = now or time.time()
        if pending:
            self.seen_request = True
        if not self.seen_request or not self.session_over(pending, now):
            self.over_since = None
            return False
        self.over_since = self.over_since or now
        return now - self.over_since >= self.QUIET_S


def _raise_request(core):
    """Who asked the running app to come forward: "user" (menu), "agent", or None."""
    path = os.path.join(core.STATE_DIR, "app.raise")
    try:
        with open(path, encoding="utf-8") as f:
            who = f.read().strip() or "user"
        os.remove(path)
        return who
    except OSError:
        return None


def _run(core, closer):
    import sc_ui
    try:
        if not core.IS_WIN:
            return _run_gtk(core, sc_ui, closer)
        return _run_webview(core, sc_ui, closer)
    except (ImportError, ValueError) as e:
        need = ("pywebview: python -m pip install --user pywebview" if core.IS_WIN else
                "GTK + WebKit: sudo apt install python3-gi gir1.2-webkit2-4.1")
        core.log(f"app: cannot open the app window ({e}); needs {need}")
        _tell_user(T(f"The ai-screen window needs {need}.\n\nUntil then, the agent's requests appear in a "
                     "plain \"Allow / Deny\" dialog.",
                     f"Для окна ai-screen нужен {need}.\n\nПока его нет, запросы агента показываются "
                     "обычным окном «Разрешить / Отклонить»."))


def _tell_user(text):
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        messagebox.showinfo(TITLE, text)
        root.destroy()
    except Exception:
        print(text, file=sys.stderr)


# ------------------------------------------------------------------ Linux: GTK + WebKit2

def _run_gtk(core, sc_ui, closer):
    import gi
    gi.require_version("Gtk", "3.0")
    try:
        gi.require_version("WebKit2", "4.1")
    except ValueError:
        gi.require_version("WebKit2", "4.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2

    GLib.set_prgname("ai-screen")          # WM_CLASS: matches StartupWMClass in the .desktop file
    GLib.set_application_name(TITLE)
    Gdk.set_program_class("ai-screen")     # the class half too, or the taskbar groups it as "Screenctl.py"
    state = {"win": None, "srv": None}

    def build(app):
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property("gtk-application-prefer-dark-theme", True)
        if os.path.exists(ICON):
            Gtk.Window.set_default_icon_from_file(ICON)
        srv, url = sc_ui.start_server(0, app_mode=True)
        state["srv"] = srv
        base = url.split("/?", 1)[0]

        win = Gtk.ApplicationWindow(application=app, title=TITLE)
        win.set_default_size(1440, 920)
        win.set_size_request(900, 600)

        bar = Gtk.HeaderBar(show_close_button=True, title=TITLE,
                            subtitle=T("control center: where the AI agent works on your screen",
                                       "центр управления: где работает ИИ-агент на вашем экране"))
        if os.path.exists(ICON):
            from gi.repository import GdkPixbuf
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(ICON, 26, 26, True)
            bar.pack_start(Gtk.Image.new_from_pixbuf(pb))
        win.set_titlebar(bar)

        ctx = WebKit2.WebContext.new_ephemeral()  # nothing of the panel is written to disk
        view = WebKit2.WebView.new_with_context(ctx)
        view.set_background_color(Gdk.RGBA(red=0.016, green=0.02, blue=0.05, alpha=1.0))  # no white flash
        s = view.get_settings()
        s.set_enable_developer_extras(False)
        s.set_enable_write_console_messages_to_stdout(False)

        def on_policy(_view, decision, kind):
            # stay on our own pages; anything else is not for this window
            if kind in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION, WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
                uri = decision.get_navigation_action().get_request().get_uri()
                if not uri.startswith(base):
                    decision.ignore()
                    return True
            return False

        view.connect("decide-policy", on_policy)
        view.connect("context-menu", lambda *_: True)  # no "reload / inspect" menu: it is an app
        view.load_uri(url)
        win.add(view)
        win.connect("delete-event", lambda *_: (app.quit(), False)[1])
        win.show_all()
        state["win"] = win
        state["req"] = None

        def watch_requests():
            # a permission request: bring the window up and keep it above until answered
            try:
                import json as _json
                with open(core.REQUEST_FILE, encoding="utf-8") as f:
                    rid = _json.load(f).get("id")
            except (OSError, ValueError):
                rid = None
            who = _raise_request(core)
            if who:
                if who == "user":
                    closer.user_opened()
                win.present()
            if closer.should_close(bool(rid)):
                core.log("app: the agent is finished, closing the window it opened")
                app.quit()
                return False
            if rid and rid != state["req"]:
                win.deiconify()
                win.set_keep_above(True)
                win.set_urgency_hint(True)
                win.present_with_time(GLib.get_monotonic_time() // 1000)
            elif not rid and state["req"]:
                win.set_keep_above(False)
                win.set_urgency_hint(False)
            state["req"] = rid
            return True

        GLib.timeout_add(300, watch_requests)

    def on_activate(app):
        if state["win"] is not None:  # launched again: bring the open window forward
            state["win"].present()
            return
        build(app)

    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
    app.connect("activate", on_activate)
    try:
        app.run([sys.argv[0]])
    finally:
        if state["srv"] is not None:
            sc_ui.stop_server(state["srv"])


class _NativeWin:
    """Our own top-level window, driven with asynchronous Win32 calls.

    pywebview's restore()/on_top/destroy() called from a helper thread marshal into the UI thread
    and wait for it; with the GIL held on one side that can freeze the whole app (seen when the
    window had been minimized). ShowWindowAsync / SetWindowPos(ASYNC) / WM_CLOSE never wait."""

    SW_RESTORE, SWP_FLAGS = 9, 0x0001 | 0x0002 | 0x0010 | 0x4000  # NOSIZE|NOMOVE|NOACTIVATE|ASYNCWINDOWPOS

    def __init__(self):
        import ctypes
        self.u = ctypes.windll.user32
        self.ctypes = ctypes
        self.hwnd = None

    def find(self):
        if self.hwnd and self.u.IsWindow(self.hwnd):
            return self.hwnd
        import ctypes.wintypes as wt
        ctypes, me, found = self.ctypes, os.getpid(), []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(h, _):
            pid = wt.DWORD()
            self.u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value == me and self.u.IsWindowVisible(h) or (pid.value == me and self.u.IsIconic(h)):
                buf = ctypes.create_unicode_buffer(64)
                self.u.GetWindowTextW(h, buf, 64)
                if buf.value == TITLE:
                    found.append(h)
                    return False
            return True

        self.u.EnumWindows(cb, 0)
        self.hwnd = found[0] if found else None
        return self.hwnd

    def bring_up(self, on_top):
        h = self.find()
        if not h:
            return
        if self.u.IsIconic(h):
            self.u.ShowWindowAsync(h, self.SW_RESTORE)
        self.u.SetWindowPos(h, -1 if on_top else -2, 0, 0, 0, 0, self.SWP_FLAGS)  # HWND_TOPMOST / NOTOPMOST

    def close(self):
        h = self.find()
        if h:
            self.u.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE


# ------------------------------------------------------------------ Windows: pywebview / WebView2

def _run_webview(core, sc_ui, closer):
    import json
    import threading
    import time
    import webview  # pip install pywebview
    srv, url = sc_ui.start_server(0, app_mode=True)
    try:
        from sc_i18n import T
        quit_msg = T("The agent is stopped and stays stopped after you close the app: it can do nothing until "
                     "you press \"Resume\" here (or allow `screenctl resume`). Close anyway?",
                     "Агент остановлен и останется на паузе после закрытия: он ничего не сможет делать, пока вы "
                     "не нажмёте здесь «Возобновить» (или не разрешите `screenctl resume`). Всё равно закрыть?")
        try:
            win = webview.create_window(TITLE, url, width=1440, height=920, min_size=(900, 600),
                                        background_color="#04050D", text_select=False,
                                        localization={"global.quitConfirmation": quit_msg})
        except TypeError:  # older pywebview without `localization`
            win = webview.create_window(TITLE, url, width=1440, height=920, min_size=(900, 600),
                                        background_color="#04050D", text_select=False)

        def watch_requests():
            last, native = None, _NativeWin()
            while not getattr(srv, "_stopping", False):
                who = _raise_request(core)
                if who:  # started again (menu or agent): come forward
                    if who == "user":
                        closer.user_opened()
                    native.bring_up(on_top=False)
                try:
                    with open(core.REQUEST_FILE, encoding="utf-8") as f:
                        rid = json.load(f).get("id")
                except (OSError, ValueError):
                    rid = None
                try:
                    if rid and rid != last:
                        native.bring_up(on_top=True)
                    elif not rid and last:
                        native.bring_up(on_top=False)
                except Exception:
                    pass
                last = rid
                try:  # closing the app while the agent is stopped: warn that the stop stays in force
                    win.confirm_close = core.is_paused()
                except Exception:
                    pass
                if closer.should_close(bool(rid)):
                    core.log("app: the agent is finished, closing the window it opened")
                    win.confirm_close = False
                    native.close()
                    return
                time.sleep(0.3)

        threading.Thread(target=watch_requests, daemon=True).start()
        kw = {"private_mode": True}
        if os.path.exists(ICON_ICO):
            kw["icon"] = ICON_ICO
        try:
            webview.start(**kw)
        except TypeError:  # older pywebview without `icon`
            kw.pop("icon", None)
            webview.start(**kw)
    finally:
        sc_ui.stop_server(srv)
