"""Local control panel for ai-screen: pick the target, watch it, stop the agent, read the log.

Served on 127.0.0.1 only. The opened link carries a single-use nonce (valid for 2 minutes,
redeemed once) that is swapped for an HttpOnly session cookie; the session secret itself
never appears in a URL or on a command line. Every request also has to carry the right Host
header (DNS rebinding) and POSTs a custom header (cross-site forms cannot send one). Neither
the nonce nor the link is ever printed, so an agent cannot drive the panel.
"""

import http.server
import io
import json
import os
import re
import secrets
import sys
import time
import urllib.parse

from PIL import Image

import screenctl as core
from sc_common import Fail
from sc_i18n import T

HERE = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(HERE, "ui", "index.html")
I18N_JS = os.path.join(HERE, "ui", "i18n.js")
COOKIE = "aiscreen"
NONCE_TTL = 120


def _serialized(fn):
    """One display connection, many request threads: python-xlib is not thread-safe, so the calls
    that reach the window system take turns. Stop, answers, log and settings never wait here."""
    def wrapper(self, *a, **k):
        with self.be_lock:
            return fn(self, *a, **k)
    wrapper.__name__ = fn.__name__
    return wrapper


class Panel:
    def __init__(self, port):
        import threading
        self.be_lock = threading.RLock()
        self.be = core.get_backend()
        self.token = secrets.token_urlsafe(32)   # the session cookie: never in a URL
        self.nonce = secrets.token_urlsafe(24)   # the login link: works once, for NONCE_TTL seconds
        self.nonce_until = time.time() + NONCE_TTL
        self.port = port

    def redeem(self, value):
        n = self.nonce
        if not n or time.time() > self.nonce_until or not secrets.compare_digest(value, n):
            return False
        self.nonce = None
        return True

    def ctx(self):
        return core.Ctx(self.be, core.load_state(), core.load_config())

    # ---- data
    @_serialized
    def state(self):
        c = self.ctx()
        raw = c.st.get("target") or {"kind": "screen"}
        try:
            tgt = core.resolve_target(c)
            name, err = core.target_name(tgt), None
        except Fail as e:
            tgt, name, err = None, None, str(e)
        grant = c.st.get("grant") or {}
        left = 0
        if grant.get("target") == core.target_key(raw):
            left = max(0, int(grant.get("until", 0) - time.time()))
        return {"version": core.VERSION, "backend": self.be.name, "target": raw, "resolved": tgt,
                "name": name, "error": err, "paused": core.is_paused(c.st), "config": c.cfg,
                "lang": __import__("sc_i18n").current(),
                "grant_left": left, "screen": dict(zip("xywh", self.be.screen_rect())),
                "monitors": self.be.monitors(), "can_flash": self.be.name == "x11",
                "hotkey": __import__("sc_overlay").hotkey_label(c.cfg.get("stop_hotkey", "ctrl+alt+q")),
                "framed": c.st.get("active_until", 0) > time.time(),
                "last_shot": (c.st.get("last_shot") or {}).get("time"),
                "access": self._access(c, grant), "activity": self._activity()}

    def _access(self, c, grant):
        """What the agent may use right now, for the "now" strip: scope, its name, seconds left."""
        left = int(grant.get("until", 0) - time.time())
        if left <= 0 or core.is_paused(c.st):
            return {"open": False}
        scope = grant.get("scope") or grant.get("target") or {}
        try:
            name = core.target_name(core.resolve_target(core.probe_ctx(c, scope)))
        except Fail:
            name = None
        return {"open": True, "kind": scope.get("kind"), "name": name, "left": left}

    def _activity(self):
        """The agent's last own step (not the panel's), and how long ago."""
        for row in self.log_lines(40):
            if row["kind"] in ("panel",):
                continue
            try:
                ts = time.mktime(time.strptime(f"{row['date']} {row['time']}", "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            return {"text": row["text"], "kind": row["kind"], "ago": max(0, int(time.time() - ts))}
        return None

    @_serialized
    def windows(self):
        act = self.be.active()
        out = []
        for wid in self.be.clients():
            try:
                d = self.be.describe(wid)
            except Exception:
                continue
            if "skip_taskbar" in d["state"]:
                continue
            out.append({"id": wid, "hex": f"0x{wid:08x}", "active": wid == act, **d})
        return out

    def rect_of(self, q):
        c = self.ctx()
        kind = q.get("kind", "target")
        if kind == "target":
            return core.resolve_target(c)
        if kind == "screen":
            x, y, w, h = self.be.screen_rect()
            return {"kind": "screen", "x": x, "y": y, "w": w, "h": h}
        if kind == "monitor":
            for m in self.be.monitors():
                if m["name"] == q.get("name"):
                    return {"kind": "monitor", **m}
            raise Fail("no such monitor")
        if kind == "window":
            wid = int(str(q.get("id")), 0)
            if not self.be.exists(wid):
                raise Fail("window is gone")
            return {"kind": "window", "id": wid, **self.be.describe(wid)}
        raise Fail("bad kind")

    @_serialized
    def thumb(self, q):
        r = self.rect_of(q)
        side = max(80, min(int(q.get("w", 480)), 1600))
        img = None
        if r["kind"] == "window":
            try:
                img = self.be.window_image(r["id"])
            except Exception:
                img = None
            if img is None and "hidden" in r.get("state", []):
                return None
        if img is None:
            img = core.grab(self.ctx(), r)
        img.thumbnail((side, side), Image.LANCZOS)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=82)
        return buf.getvalue()

    def log_lines(self, n):
        try:
            with open(core.LOG_FILE, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-n:]
        except OSError:
            return []
        out = []
        for ln in reversed(lines):
            m = re.match(r"(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d) (.*)", ln.rstrip("\n"))
            if not m:
                continue
            text = m.group(3)
            kind = ("approved" if text.startswith("APPROVED") else "denied" if text.startswith("DENIED")
                    else "auto" if text.startswith("auto-approved") else "panel" if text.startswith("panel:")
                    else "select" if text.startswith("select") else "action")
            text = re.sub(r"^(APPROVED|DENIED) via [^:]+: ", "", text)
            text = re.sub(r"^auto-approved by session grant: ", "", text)
            text = re.sub(r"^panel: ", "", text)
            out.append({"date": m.group(1), "time": m.group(2), "kind": kind, "text": text})
        return out

    def shots(self):
        try:
            names = sorted(os.listdir(core.SHOT_DIR), reverse=True)[:12]
        except OSError:
            return []
        return [{"name": n, "time": os.path.getmtime(os.path.join(core.SHOT_DIR, n))}
                for n in names if n.endswith((".png", ".jpg"))]

    # ---- actions
    @_serialized
    def select(self, body):
        kind = body.get("kind")
        if kind == "screen":
            t = {"kind": "screen"}
        elif kind == "monitor":
            t = {"kind": "monitor", "name": str(body.get("name"))}
        elif kind == "window":
            t = {"kind": "window", "id": int(str(body.get("id")), 0)}
        else:
            raise Fail("bad kind")
        c = self.ctx()
        probe = dict(c.st, target=t)
        core.resolve_target(core.Ctx(self.be, probe, c.cfg))  # validates before saving
        core.set_target(c, t)
        core.log(f"panel: target chosen by the user: {core.target_name(core.resolve_target(c))}")
        if not core.is_paused(c.st):
            core.touch_active(c, require_stop=False)  # show the frame on what the user just chose

    def pick(self):
        wid = core.get_backend().pick(60)  # its own display connection: waits up to a minute for the click
        c = self.ctx()
        with self.be_lock:
            core.set_target(c, {"kind": "window", "id": wid})
        core.log(f"panel: target picked by click: {core.target_name(core.resolve_target(c))}")
        if not core.is_paused(c.st):
            core.touch_active(c, require_stop=False)

    def flash(self, body):
        with self.be_lock:
            rect = self.rect_of(body)
        be = core.get_backend()  # its own connection: the flash holds the frame for a second
        return bool(getattr(be, "flash", lambda *_: False)(rect))

    def pause(self, body):
        on = bool(body.get("paused"))
        core.set_paused(on, "panel")  # a stop also drops the grant: the agent asks for the window again
        core.log("panel: agent " + ("PAUSED by the user" if on else "resumed by the user"))

    def request(self):
        """The pending permission request, if the agent is waiting for one."""
        try:
            with open(core.REQUEST_FILE, encoding="utf-8") as f:
                req = json.load(f)
        except (OSError, ValueError):
            return None
        if req.get("created", 0) + req.get("timeout", 0) < time.time():
            return None
        return req

    def visible_request(self):
        """The request is shown only once the input guard watches it (or failed to start: then
        any "Allow" is refused in answer()), so no synthetic click can slip in before the guard."""
        req = self.request()
        if req and getattr(self, "guard_for", None) != req["id"]:
            return None
        return req

    def answer(self, body):
        req = self.request()
        if not req or body.get("id") != req["id"]:
            raise Fail("this request is no longer waiting")
        ok = bool(body.get("ok"))
        guard = getattr(self, "guard", None)
        if ok and (guard is None or getattr(self, "guard_for", None) != req["id"] or not guard.ok):
            ok = False  # fail closed: without the input guard a synthetic click could have pressed "Allow"
            core.log("panel: input guard is not active; the request was refused")
        elif ok and guard.injected():
            ok = False
            core.log("panel: synthetic input appeared while the request was open; the request was refused")
        tmp = core.ANSWER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"id": req["id"], "ok": ok, "at": time.time()}, f)
        os.replace(tmp, core.ANSWER_FILE)
        core.log(f"panel: the user {'ALLOWED' if ok else 'DENIED'} access to {req.get('target_name') or 'a window'}")

    def settings(self):
        import sc_overlay
        cfg = core.load_config()
        style = cfg.get("overlay_style") if cfg.get("overlay_style") in sc_overlay.STYLES else "cosmic"
        import sc_bg
        return {**{k: cfg[k] for k in core.SPEED_KEYS}, "overlay_style": style,
                "language": cfg["language"], "lang": __import__("sc_i18n").current(),
                "background_mode": cfg["background_mode"], "bg": sc_bg.status(),
                "styles": [{"key": k, "name": T(*v["name"]), "outer": v["outer"], "inner": v["inner"], "hl": v["hl"],
                            "comets": bool(v["comets"])} for k, v in sc_overlay.STYLES.items()]}

    def save_settings(self, body):
        import sc_overlay
        try:
            with open(core.CONFIG_FILE, encoding="utf-8-sig") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            raw = {}
        changed = []
        for k in core.SPEED_KEYS:
            if k in body:
                v = round(max(0.25, min(float(body[k]), 4.0)), 2)
                if raw.get(k) != v:
                    raw[k] = v
                    changed.append(f"{k}={v}")
        if body.get("overlay_style") in sc_overlay.STYLES and raw.get("overlay_style") != body["overlay_style"]:
            raw["overlay_style"] = body["overlay_style"]
            changed.append(f"overlay_style={body['overlay_style']}")
        if body.get("language") in ("auto", "en", "ru") and raw.get("language", "auto") != body["language"]:
            raw["language"] = body["language"]
            changed.append(f"language={body['language']}")
        if isinstance(body.get("background_mode"), bool) and raw.get("background_mode", False) != body["background_mode"]:
            import sc_bg
            raw["background_mode"] = body["background_mode"]
            changed.append(f"background_mode={body['background_mode']}")
            if body["background_mode"]:
                sc_bg.install_hosts()  # the browsers may now start the bridge for the extension
            else:
                sc_bg.detach_all()
                sc_bg.remove_hosts()
        if changed:
            os.makedirs(os.path.dirname(os.path.abspath(core.CONFIG_FILE)), exist_ok=True)
            tmp = core.CONFIG_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(raw, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, core.CONFIG_FILE)
            core.log("panel: settings changed by the user: " + ", ".join(changed))

    def revoke(self):
        st = core.load_state()
        st.pop("grant", None)
        core.save_state(st)
        core.log("panel: session permission revoked")


def make_handler(panel):
    class H(http.server.BaseHTTPRequestHandler):
        server_version = "ai-screen"
        timeout = 15  # a half-open connection cannot hold the panel (and its Stop button)

        def log_message(self, *_):
            pass

        def _host_ok(self):
            return self.headers.get("Host", "") in (f"127.0.0.1:{panel.port}", f"localhost:{panel.port}")

        def _authed(self):
            for part in self.headers.get("Cookie", "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE and secrets.compare_digest(v, panel.token):
                    return True
            return False

        def _send(self, code, body=b"", ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "bad host"})
            u = urllib.parse.urlsplit(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if u.path == "/" and "t" in q:
                if not panel.redeem(q["t"]):
                    return self._send(403, T("This link has expired or was already used: start the ai-screen app again",
                                             "Ссылка устарела или уже открыта: запустите приложение ai-screen заново"),
                                      "text/plain; charset=utf-8")
                # swap the token in the URL for a cookie, so it is not left in the address bar or history
                return self._send(302, b"", extra={
                    "Location": "/",
                    "Set-Cookie": f"{COOKIE}={panel.token}; HttpOnly; SameSite=Strict; Path=/"})
            if not self._authed():
                return self._send(403, T("No access: open the panel with `screenctl ui`",
                                         "Нет доступа: откройте панель командой screenctl ui"),
                                  "text/plain; charset=utf-8")
            try:
                if u.path == "/":
                    with open(INDEX, "rb") as f:
                        return self._send(200, f.read(), "text/html; charset=utf-8")
                if u.path == "/i18n.js":
                    with open(I18N_JS, "rb") as f:
                        return self._send(200, f.read(), "text/javascript; charset=utf-8")
                if u.path == "/api/state":
                    return self._send(200, panel.state())
                if u.path == "/api/windows":
                    return self._send(200, panel.windows())
                if u.path == "/api/log":
                    return self._send(200, panel.log_lines(int(q.get("n", 60))))
                if u.path == "/api/settings":
                    return self._send(200, panel.settings())
                if u.path == "/api/request":
                    return self._send(200, {"request": panel.visible_request()})
                if u.path == "/api/shots":
                    return self._send(200, panel.shots())
                if u.path == "/thumb":
                    data = panel.thumb(q)
                    return self._send(204) if data is None else self._send(200, data, "image/jpeg")
                m = re.fullmatch(r"/shot/([\w.-]+\.(?:png|jpg))", u.path)
                if m:
                    path = os.path.join(core.SHOT_DIR, m.group(1))
                    if not os.path.isfile(path):
                        return self._send(404, {"error": "no such shot"})
                    if "w" in q:
                        img = Image.open(path)
                        img.thumbnail((int(q["w"]), int(q["w"])), Image.LANCZOS)
                        buf = io.BytesIO()
                        img.convert("RGB").save(buf, "JPEG", quality=80)
                        return self._send(200, buf.getvalue(), "image/jpeg")
                    with open(path, "rb") as f:
                        return self._send(200, f.read(), "image/png" if path.endswith(".png") else "image/jpeg")
                return self._send(404, {"error": "not found"})
            except Fail as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:  # keep the panel alive whatever one request does
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

        def do_POST(self):
            if not self._host_ok() or not self._authed() or self.headers.get("X-AI-Screen") != "1":
                return self._send(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                path = urllib.parse.urlsplit(self.path).path
                if path == "/api/select":
                    panel.select(body)
                elif path == "/api/pick":
                    panel.pick()
                elif path == "/api/flash":
                    return self._send(200, {"ok": panel.flash(body)})
                elif path == "/api/pause":
                    panel.pause(body)
                elif path == "/api/settings":
                    panel.save_settings(body)
                elif path == "/api/answer":
                    panel.answer(body)
                elif path == "/api/revoke":
                    panel.revoke()
                elif path == "/api/bg-folder":  # the folder to pick in the browser's "Load unpacked"
                    import subprocess
                    import sc_bg
                    opener = ["explorer"] if core.IS_WIN else ["xdg-open"]
                    subprocess.Popen(opener + [sc_bg.EXTENSION_DIR], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    return self._send(404, {"error": "not found"})
                return self._send(200, {"ok": True})
            except Fail as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    return H


def start_server(port=0, app_mode=False):
    """Serve the panel from a background thread; returns (server, one-time login URL).

    In app mode a heartbeat file tells screenctl that requests can be shown here.
    """
    import threading
    class Server(http.server.ThreadingHTTPServer):
        daemon_threads = True

    try:
        srv = Server(("127.0.0.1", port), None)
    except OSError:
        srv = Server(("127.0.0.1", 0), None)
    panel = Panel(srv.server_address[1])
    srv.RequestHandlerClass = make_handler(panel)
    core.log(f"panel: started on 127.0.0.1:{panel.port}")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if app_mode:
        def beat():
            while not getattr(srv, "_stopping", False):
                try:
                    with open(core.APP_ALIVE, "w") as f:
                        json.dump({"time": time.time(), "pid": os.getpid()}, f)
                except OSError:
                    pass
                time.sleep(1)
        threading.Thread(target=beat, daemon=True).start()
        threading.Thread(target=guard_requests, args=(srv, panel), daemon=True).start()
    return srv, f"http://127.0.0.1:{panel.port}/?t={panel.nonce}"


def _asker_alive(req):
    """A request counts only while the screenctl process that asked still has its `asking` marker:
    an agent killed mid-question must not leave the user's own input tools blocked."""
    if not req:
        return False
    pid = str(req.get("id", "")).rpartition("-")[2]
    return not pid.isdigit() or os.path.exists(os.path.join(core.ASKING_DIR, pid))


def guard_requests(srv, panel):
    """While a permission request waits for the user, synthetic input is dropped (Windows) or
    noticed (Linux/X11). Each request gets a fresh guard, started before the request is shown."""
    import sc_guard
    blocker, watching = None, None
    try:
        while not getattr(srv, "_stopping", False):
            req = panel.request()
            want = req["id"] if _asker_alive(req) else None
            if want != watching:
                panel.guard_for = None
                if blocker is not None:
                    blocker.stop()
                    blocker = None
                if want is not None:
                    blocker = sc_guard.block_injected_input().start()
                panel.guard, watching = blocker, want
                panel.guard_for = want
            time.sleep(0.1)
    finally:
        panel.guard_for = None
        if blocker is not None:
            blocker.stop()


def stop_server(srv):
    srv._stopping = True
    try:
        os.remove(core.APP_ALIVE)  # no more requests here
    except OSError:
        pass
    srv.shutdown()
    srv.server_close()
    core.log("panel: stopped")


if __name__ == "__main__":
    sys.exit("run it as: screenctl ui")
