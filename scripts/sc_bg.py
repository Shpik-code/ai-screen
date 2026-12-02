"""Background mode: the agent works in the user's own open browser tab without the mouse and keyboard.

Chrome, Chromium, Yandex Browser, Edge, Brave, Vivaldi, Opera (not Firefox: it has no debugger API for
extensions). The ai-screen extension relays the browser's debugger protocol for the tab the user allowed;
it talks to this program through native messaging (sc_bridge.py, a socket only this user can open).
Clicks and keys are real input events delivered to the page, so they work while the window is behind
others and the user keeps using the mouse. While attached, the browser shows its own bar "ai-screen is
debugging this browser"; `done` detaches.

Off by default: the user switches it on in the app's settings (config `background_mode`). The same
permission gate applies; only the way the steps reach the page changes.

Coordinates in this mode are page (CSS) pixels of the tab's viewport (scaled like a shot), and `shot`
is taken by the browser in the same pixels, so `click X Y` after a `shot` lands where the image shows.
"""

import base64
import glob
import json
import os
import re
import socket
import sys
import time

import sc_core as core
import sc_perceive as sp
from sc_common import Fail
from sc_core import Plan
from sc_i18n import T

EXT_ID = "ldjoegbkdjpboeggpfmadknbidggcjhh"  # fixed by the public key in browser-extension/manifest.json
HOST_NAME = "app.aiscreen.bridge"
ROOT = os.path.dirname(core.HERE)
# a folder install keeps it beside scripts/, a pip install inside the package
EXTENSION_DIR = next((d for d in (os.path.join(ROOT, "browser-extension"), os.path.join(core.HERE, "browser-extension"))
                      if os.path.isdir(d)), os.path.join(ROOT, "browser-extension"))
BRIDGES_DIR = os.path.join(core.STATE_DIR, "bridges")
CALL_TIMEOUT_S = 35
MAX_ELEMENTS = 3000
NAME_MAX = 300
WHEEL_PX = 100
MAX_SHOT_SIDE = 1280
# user config folders of Chromium-family browsers on Linux: <dir>/NativeMessagingHosts/<host>.json
LINUX_BROWSER_DIRS = ("google-chrome", "google-chrome-beta", "google-chrome-unstable", "chromium",
                      "yandex-browser", "yandex-browser-beta", "microsoft-edge", "microsoft-edge-beta",
                      "BraveSoftware/Brave-Browser", "vivaldi", "opera")
WIN_REG_KEYS = (r"Software\Google\Chrome", r"Software\Chromium", r"Software\Yandex\YandexBrowser",
                r"Software\Microsoft\Edge", r"Software\BraveSoftware\Brave-Browser", r"Software\Vivaldi")
CHROMIUM_RE = re.compile(r"chrom|yandex|msedge|edge|brave|vivaldi|opera", re.I)
COMMANDS = ("see", "find", "click", "move", "drag", "scroll", "type", "key", "wait", "expect", "page", "url",
            "goto", "reveal", "highlight", "mark", "shot", "zoom")


# ---------------------------------------------------------------- setup (native messaging host)

def launcher_path():
    return os.path.join(core.HERE, "ai-screen-bridge.cmd" if core.IS_WIN else "ai-screen-bridge")


def host_manifest():
    return {"name": HOST_NAME, "description": "ai-screen background mode bridge", "path": launcher_path(),
            "type": "stdio", "allowed_origins": [f"chrome-extension://{EXT_ID}/"]}


def _linux_host_dirs():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return [os.path.join(base, d, "NativeMessagingHosts") for d in LINUX_BROWSER_DIRS
            if os.path.isdir(os.path.join(base, d))]


def install_hosts():
    """Register the bridge with every Chromium-family browser of this user. Returns where."""
    done = []
    if core.IS_WIN:
        import winreg
        path = os.path.join(core.STATE_DIR, f"{HOST_NAME}.json")
        core.makedirs(core.STATE_DIR)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(host_manifest(), f, indent=2)
        for key in WIN_REG_KEYS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + "\\NativeMessagingHosts\\" + HOST_NAME) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, path)
            done.append(key)
    else:
        os.chmod(launcher_path(), 0o755)
        for d in _linux_host_dirs():
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"{HOST_NAME}.json"), "w", encoding="utf-8") as f:
                json.dump(host_manifest(), f, indent=2)
            done.append(d)
    core.log("background mode: bridge registered for " + (", ".join(done) or "no browser found"))
    return done


def remove_hosts():
    if core.IS_WIN:
        import winreg
        for key in WIN_REG_KEYS:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key + "\\NativeMessagingHosts\\" + HOST_NAME)
            except OSError:
                pass
        return
    for d in _linux_host_dirs():
        try:
            os.remove(os.path.join(d, f"{HOST_NAME}.json"))
        except OSError:
            pass


def status():
    """For the app: is it on, which browsers have the extension connected right now."""
    return {"enabled": bool(core.load_config().get("background_mode")), "extension_dir": EXTENSION_DIR,
            "connected": [b.get("ua", "") for b in bridges()]}


# ---------------------------------------------------------------- talking to the extension

def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def bridges():
    out = []
    for p in glob.glob(os.path.join(BRIDGES_DIR, "*.json")):
        try:
            with open(p) as f:
                b = json.load(f)
        except (OSError, ValueError):
            continue
        sock = p[:-5] + ".sock"
        if _pid_alive(b.get("pid")) and (os.path.exists(sock) or b.get("port")):
            out.append(dict(b, sock=sock))
    return out


class Bridge:
    def __init__(self, info):
        self.info = info
        if info.get("port"):  # the Windows fallback: loopback TCP plus the secret from the info file
            self.s = socket.create_connection(("127.0.0.1", info["port"]), timeout=CALL_TIMEOUT_S)
        else:
            self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.s.settimeout(CALL_TIMEOUT_S)
            self.s.connect(info["sock"])
        self.f = self.s.makefile("rwb")
        if info.get("token"):
            self.f.write(info["token"].encode() + b"\n")
            self.f.flush()

    def call(self, op, **kw):
        self.f.write(json.dumps(dict(kw, op=op), ensure_ascii=False).encode("utf-8") + b"\n")
        self.f.flush()
        line = self.f.readline()
        if not line:
            raise Fail("background mode: the browser closed the connection")
        rep = json.loads(line)
        if not rep.get("ok"):
            raise Fail(f"background mode: {rep.get('error')}")
        return rep.get("result")


class Tab:
    """One browser tab driven over the debugger protocol, in an isolated world the page cannot see."""

    def __init__(self, bridge, tab_id, title=""):
        self.b, self.id, self.title = bridge, tab_id, title
        self.ctx = None

    def cdp(self, method, **params):
        return self.b.call("cdp", tabId=self.id, method=method, params=params)

    def world(self):
        if self.ctx is None:
            tree = self.cdp("Page.getFrameTree")
            self.ctx = self.cdp("Page.createIsolatedWorld", frameId=tree["frameTree"]["frame"]["id"],
                                worldName="ai-screen")["executionContextId"]
            self.cdp("Emulation.setFocusEmulationEnabled", enabled=True)  # keys reach a page in a background window
        return self.ctx

    def js(self, expr):
        for attempt in (1, 2):
            try:
                r = self.cdp("Runtime.evaluate", expression=expr, contextId=self.world(), returnByValue=True,
                             awaitPromise=True)
                break
            except Fail as e:
                if attempt == 2 or "context" not in str(e).lower():
                    raise
                self.ctx = None  # the page navigated: a new document, a new world
        if r.get("exceptionDetails"):
            raise Fail("background mode: page script failed: " + str(r["exceptionDetails"].get("text"))[:200])
        return r.get("result", {}).get("value")


def _chromium(tgt):
    return bool(CHROMIUM_RE.search(f"{tgt.get('class') or ''} {tgt.get('title') or ''}"))


_TAB = {}


def tab_for(c, tgt):
    """The tab shown in the target window, or None (mode off, not a Chromium browser, no extension)."""
    if not c.cfg.get("background_mode") or tgt.get("kind") != "window" or not _chromium(tgt):
        return None
    key = (tgt.get("id"), tgt.get("title"))
    if key in _TAB:
        return _TAB[key]
    found = None
    title = (tgt.get("title") or "").strip()
    infos = bridges()
    infos.sort(key=lambda b: b.get("browser_pid") != tgt.get("pid"))  # the window's own browser first
    for info in infos:
        try:
            br = Bridge(info)
            wins = br.call("windows")
        except (OSError, Fail, ValueError):
            continue
        cands = []
        for w in wins:
            for t in w["tabs"]:
                if t["active"] and t["title"] and title.startswith(t["title"].strip()):
                    cands.append((len(t["title"]), w.get("focused", False), t))
        if cands:
            cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
            t = cands[0][2]
            found = Tab(br, t["tabId"], t["title"])
            break
    _TAB[key] = found
    return found


def detach_all():
    for info in bridges():
        try:
            Bridge(info).call("detach")
        except (OSError, Fail, ValueError):
            pass


# ---------------------------------------------------------------- reading the page

SNAPSHOT_JS = r"""
(() => {
  const MAX = %(max)d, NMAX = %(nmax)d;
  const ROLE = {A: "link", BUTTON: "button", SELECT: "combobox", TEXTAREA: "edit", OPTION: "listitem", LI: "listitem",
    IMG: "image", SUMMARY: "button", H1: "heading", H2: "heading", H3: "heading", H4: "heading", H5: "heading", H6: "heading"};
  const ARIA = {textbox: "edit", searchbox: "edit", tab: "tabitem", menuitemcheckbox: "menuitem", menuitemradio: "menuitem",
    option: "listitem", radio: "radiobutton", switch: "checkbox", gridcell: "dataitem", cell: "dataitem", treeitem: "treeitem"};
  const clip = (s) => (s || "").replace(/\s+/g, " ").trim().slice(0, NMAX);
  const own = (e) => { let s = ""; for (const n of e.childNodes) if (n.nodeType === 3) s += n.nodeValue; return clip(s); };
  function role(e) {
    const r = e.getAttribute("role");
    if (r) return ARIA[r] || r;
    if (e.tagName === "INPUT") {
      const t = (e.type || "text").toLowerCase();
      if (t === "hidden") return "";
      return t === "checkbox" ? "checkbox" : t === "radio" ? "radiobutton" : ["button", "submit", "reset", "image"].includes(t) ? "button" : "edit";
    }
    if (e.isContentEditable && e.getAttribute("contenteditable") !== null) return "edit";
    return ROLE[e.tagName] || "text";
  }
  function name(e, r) {
    const a = e.getAttribute("aria-label"); if (a) return clip(a);
    if (r === "edit" || r === "combobox")
      return clip(e.getAttribute("placeholder") || (e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute("name") || e.title);
    if (r === "image") return clip(e.alt || e.title);
    if (r === "text" || r === "heading") return own(e) || (r === "heading" ? clip(e.innerText) : "");
    return clip(e.innerText || e.value || e.title || own(e));
  }
  const out = [], els = [];
  const active = document.activeElement;
  function visit(root) {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    for (let e = w.currentNode; e && out.length < MAX; e = w.nextNode()) {
      if (e.shadowRoot) visit(e.shadowRoot);
      if (e.nodeType !== 1 || ["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HTML", "BODY", "HEAD"].includes(e.tagName)) continue;
      const r = role(e); if (!r) continue;
      const n = name(e, r);
      const pw = e.tagName === "INPUT" && (e.type || "").toLowerCase() === "password";
      const val = r === "edit" && !pw ? clip(e.isContentEditable ? e.innerText : e.value)
        : (r === "link" && e.href ? String(e.href).slice(0, 2000) : "");
      if (!n && !val && (r === "text" || r === "heading")) continue;
      const b = e.getBoundingClientRect();
      if (b.width < 1 || b.height < 1) continue;
      const cs = getComputedStyle(e);
      if (cs.visibility === "hidden" || cs.display === "none" || +cs.opacity === 0) continue;
      els.push(e);
      out.push({name: n, role: r === "heading" ? "text" : r, x: Math.round(b.left), y: Math.round(b.top),
        w: Math.round(b.width), h: Math.round(b.height),
        enabled: !e.disabled && e.getAttribute("aria-disabled") !== "true", focused: e === active,
        value: val || null, password: pw});
    }
  }
  visit(document.body || document.documentElement);
  window.__aiScreenEls = els;
  return {els: out, vw: innerWidth, vh: innerHeight, title: document.title, url: location.href};
})()
"""


def snapshot(tab):
    r = tab.js(SNAPSHOT_JS % {"max": MAX_ELEMENTS, "nmax": NAME_MAX})
    for i, e in enumerate(r["els"]):
        e["i"] = i
        e["aid"] = ""
    return r


def _view(snap):
    return {"x": 0, "y": 0, "w": snap["vw"], "h": snap["vh"]}


def _not_met(msg):
    import sc_text
    return sc_text.NotMet(msg)


def locate(tab, query, role=None, nth=None):
    snap = snapshot(tab)
    ms = sp.match(snap["els"], query, role, nth)
    if not ms:
        raise _not_met(f"nothing matching «{query}»" + (f" with role {role}" if role else "")
                       + " on the page (background mode). `see --all` lists what is there")
    if nth is None:
        top = [m for m in ms if m["score"] == ms[0]["score"]]
        if len({(m["x"], m["y"], m["w"], m["h"]) for m in top}) > 1:
            listing = "\n".join(sp.format_line(k, m, lambda p: p) for k, m in enumerate(top[:8], 1))
            raise _not_met(f"«{query}» matches {len(top)} elements; add --nth N or --role:\n{listing}")
    best = ms[0]
    if not best.get("enabled", True):
        raise _not_met(f"«{best.get('name') or query}» is disabled right now")
    return best, snap


def bring_into_view(tab, el):
    """Scroll the element to the middle of the viewport (as find-in-page does); its fresh rect."""
    r = tab.js(f"""(() => {{ const e = (window.__aiScreenEls || [])[{el['i']}]; if (!e) return null;
        e.scrollIntoView({{block: "center", inline: "center", behavior: "instant"}});
        const b = e.getBoundingClientRect(); return {{x: b.left, y: b.top, w: b.width, h: b.height}}; }})()""")
    if not r:
        raise Fail("background mode: the element went away before it could be used")
    return r


def click_point_js(tab, el):
    """A point of the element that the element itself receives (not a popup or a sticky bar over it)."""
    return tab.js(f"""(() => {{ const e = (window.__aiScreenEls || [])[{el['i']}]; if (!e) return null;
        const b = e.getBoundingClientRect();
        const xs = [.5, .25, .75, .1, .9], ys = [.5, .3, .7];
        for (const fy of ys) for (const fx of xs) {{
          const x = b.left + b.width * fx, y = b.top + b.height * fy;
          if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
          const hit = document.elementFromPoint(x, y);
          if (hit && (hit === e || e.contains(hit) || hit.contains(e))) return [x, y];
        }}
        return [b.left + b.width / 2, b.top + b.height / 2]; }})()""")


# ---------------------------------------------------------------- input

MODS = {"alt": 1, "ctrl": 2, "control": 2, "control_l": 2, "meta": 4, "super": 4, "shift": 8}
KEYS = {"return": ("Enter", "Enter", 13, "\r"), "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""),
        "escape": ("Escape", "Escape", 27, ""), "esc": ("Escape", "Escape", 27, ""),
        "backspace": ("Backspace", "Backspace", 8, ""), "delete": ("Delete", "Delete", 46, ""),
        "space": (" ", "Space", 32, " "), "up": ("ArrowUp", "ArrowUp", 38, ""), "down": ("ArrowDown", "ArrowDown", 40, ""),
        "left": ("ArrowLeft", "ArrowLeft", 37, ""), "right": ("ArrowRight", "ArrowRight", 39, ""),
        "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""), "page_up": ("PageUp", "PageUp", 33, ""),
        "pageup": ("PageUp", "PageUp", 33, ""), "page_down": ("PageDown", "PageDown", 34, ""),
        "pagedown": ("PageDown", "PageDown", 34, "")}
# editing shortcuts do nothing as bare synthetic keys in Chromium: the editor command goes with them
EDIT_COMMANDS = {(2, "a"): "selectAll", (2, "c"): "copy", (2, "x"): "cut", (2, "v"): "paste",
                 (2, "z"): "undo", (2, "y"): "redo", (0, "backspace"): "deleteBackward",
                 (0, "delete"): "deleteForward"}


def key_events(combo):
    """The keyDown/keyUp parameters of one combo like ctrl+a, shift+Tab, Return, F5."""
    names = [p.strip().lower() for p in re.split(r"\+(?=.)", combo) if p.strip()]
    if not names:
        raise Fail(f"empty key combo «{combo}»")
    mods = 0
    for m in names[:-1]:
        if m not in MODS:
            raise Fail(f"unknown modifier «{m}» in {combo}")
        mods |= MODS[m]
    last = names[-1]
    if last in KEYS:
        key, code, vk, text = KEYS[last]
    elif len(last) == 1:
        key = last
        vk = ord(last.upper()) if last.isascii() and last.isalnum() else 0
        code = f"Key{last.upper()}" if last.isascii() and last.isalpha() else f"Digit{last}" if last.isdigit() else ""
        text = last if not mods & 7 else ""
    elif re.fullmatch(r"f\d{1,2}", last):
        key = code = last.upper()
        vk, text = 111 + int(last[1:]), ""
    else:
        raise Fail(f"unknown key «{last}» (background mode: letters, digits, Enter, Tab, Escape, arrows, F1-F12 …)")
    down = {"type": "keyDown" if text else "rawKeyDown", "key": key, "code": code, "windowsVirtualKeyCode": vk,
            "modifiers": mods}
    if text:
        down["text"] = down["unmodifiedText"] = text
    cmd = EDIT_COMMANDS.get((mods, last))
    if cmd:
        down["commands"] = [cmd]
    up = {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods}
    return down, up


def key_combo(tab, combo):
    down, up = key_events(combo)
    tab.cdp("Input.dispatchKeyEvent", **down)
    tab.cdp("Input.dispatchKeyEvent", **up)


def mouse(tab, x, y, button="left", count=1):
    tab.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    for n in range(1, count + 1):
        tab.cdp("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button=button, clickCount=n)
        tab.cdp("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button=button, clickCount=n)


def type_text(tab, text, newline="enter"):
    lines = text.replace("\r\n", "\n").split("\n")
    for k, line in enumerate(lines):
        if line:
            tab.cdp("Input.insertText", text=line)
        if k + 1 < len(lines):
            key_combo(tab, "shift+Return" if newline == "shift-enter" else "Return")


# ---------------------------------------------------------------- output helpers

def _scale(c):
    return float(c.st.get("bg_scale") or 1.0)


def _fmt(k, el, c, full=False):
    s = _scale(c)
    return sp.format_line(k, el, lambda p: (p[0] * s, p[1] * s), full)


def _where(el, snap):
    if sp.visible_in(el, _view(snap)):
        return ""
    cy = el["y"] + el["h"] / 2
    return f" [↓ ~{int(cy - snap['vh'])}px]" if cy >= snap["vh"] else f" [↑ ~{int(-cy)}px]"


def _header(snap, n, what="elements"):
    return f"tab «{snap['title'][:80]}» (background mode, no mouse): {n} {what}; coordinates = shot px of the page"


def _after(c, tab, args):
    """--shot / --wait after an action, in background terms."""
    wait = getattr(args, "wait", 0) or 0
    if getattr(args, "shot", False):
        time.sleep(max(wait, 400) / 1000)
        path, k, size, view = _capture(tab)
        c.st["bg_scale"] = k
        c.save()
        print(f"image: {path}\nsize: {size[0]}x{size[1]} (page {view[0]}x{view[1]} px, scale {k:.3f})")
    elif wait:
        time.sleep(wait / 1000)


# ---------------------------------------------------------------- the commands

def plan_see(c, tab, args):
    rx = core.safe_regex(args.filter) if args.filter else None

    def run():
        snap = snapshot(tab)
        els = snap["els"] if args.all else [e for e in snap["els"] if sp.visible_in(e, _view(snap))]
        if rx:
            els = [e for e in els if rx.search(f"{e['name']} {e.get('value') or ''}")]
        if args.role:
            els = [e for e in els if sp._role_ok(e["role"], args.role)]
        print(_header(snap, len(els)))
        shown, footer = sp.page_of(els, getattr(args, "offset", 0), args.limit)
        for k, e in enumerate(shown, getattr(args, "offset", 0) + 1):
            print(_fmt(k, e, c, getattr(args, "full", False)) + _where(e, snap))
        if footer:
            print(footer)
        if not els:
            print("no element matches (`see --all` includes the scrolled-away part)" if (rx or args.role)
                  else "the page shows no text")
    return Plan(T(f"Read the page in the tab «{tab.title}» (background mode).",
                  f"Прочитать страницу во вкладке «{tab.title}» (фоновый режим)."), run, label="see")


def plan_find(c, tab, args):
    def run():
        snap = snapshot(tab)
        ms = sp.match(snap["els"], args.query, args.role)
        if not ms:
            raise _not_met(f"«{args.query}» is not on this page")
        for k, e in enumerate(ms[:args.limit], 1):
            print(_fmt(k, e, c, getattr(args, "full", False)) + _where(e, snap))
    return Plan(T(f"Find «{args.query}» in the tab «{tab.title}».", f"Найти «{args.query}» во вкладке «{tab.title}»."),
                run, label=f"find «{args.query}»")


def _target_point(c, tab, args):
    """(x, y, element) in page px: by --text (scrolled into view) or from shot coordinates."""
    q = getattr(args, "text_q", None)
    if q:
        el, _ = locate(tab, q, args.role, args.nth)
        bring_into_view(tab, el)
        x, y = click_point_js(tab, el)
        return x, y, el
    if args.x is None or args.y is None:
        raise Fail(f"`{args.cmd}` needs X Y or --text 'label'")
    s = _scale(c)
    return args.x / s, args.y / s, None


def _say(el, verb, x, y):
    return f"{verb} «{el['name'][:60]}» at page {x:.0f},{y:.0f}" if el else f"{verb} at page {x:.0f},{y:.0f}"


def _what(args):
    q = getattr(args, "text_q", None)
    return f"«{q}»" if q else f"{args.x:g},{args.y:g}" if args.x is not None else "?"


def plan_click(c, tab, args):
    if not 1 <= args.count <= core.MAX_CLICK_COUNT:
        raise Fail(f"--count must be 1..{core.MAX_CLICK_COUNT}")

    def run():
        core.failsafe(c)
        x, y, el = _target_point(c, tab, args)
        mouse(tab, x, y, args.button, args.count)
        core.log(f"bg click {args.button} x{args.count} page({x:.0f},{y:.0f})" + (f" «{el['name'][:40]}»" if el else ""))
        print(_say(el, f"clicked {args.button} x{args.count}", x, y))
        _after(c, tab, args)
    return Plan(T(f"Click {_what(args)} in the tab «{tab.title}» (background mode, your mouse stays free).",
                  f"Клик по {_what(args)} во вкладке «{tab.title}» (фоновый режим, ваша мышь свободна)."), run,
                label=f"click {_what(args)}")


def plan_move(c, tab, args):
    def run():
        x, y, el = _target_point(c, tab, args)
        tab.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        print(_say(el, "hovering", x, y))
        _after(c, tab, args)
    return Plan(T(f"Hover over {_what(args)} in the tab «{tab.title}».",
                  f"Навести указатель на {_what(args)} во вкладке «{tab.title}»."), run, label="move")


def plan_drag(c, tab, args):
    def run():
        s = _scale(c)
        x1, y1, x2, y2 = args.x1 / s, args.y1 / s, args.x2 / s, args.y2 / s
        tab.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x1, y=y1)
        tab.cdp("Input.dispatchMouseEvent", type="mousePressed", x=x1, y=y1, button=args.button, clickCount=1)
        for k in range(1, 11):
            tab.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x1 + (x2 - x1) * k / 10,
                    y=y1 + (y2 - y1) * k / 10, button=args.button)
        tab.cdp("Input.dispatchMouseEvent", type="mouseReleased", x=x2, y=y2, button=args.button, clickCount=1)
        print(f"dragged page {x1:.0f},{y1:.0f} -> {x2:.0f},{y2:.0f}")
        _after(c, tab, args)
    return Plan(T(f"Drag in the tab «{tab.title}».", f"Перетащить во вкладке «{tab.title}»."), run, label="drag")


def plan_scroll(c, tab, args):
    if not 1 <= args.amount <= core.MAX_SCROLL:
        raise Fail(f"amount must be 1..{core.MAX_SCROLL}")

    def run():
        vw, vh = tab.js("[innerWidth, innerHeight]")
        s = _scale(c)
        x, y = (args.at[0] / s, args.at[1] / s) if args.at else (vw / 2, vh / 2)
        dx = {"left": -1, "right": 1}.get(args.direction, 0) * WHEEL_PX * args.amount
        dy = {"up": -1, "down": 1}.get(args.direction, 0) * WHEEL_PX * args.amount
        tab.cdp("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=dx, deltaY=dy)
        time.sleep(0.15)
        print(f"scrolled {args.direction} x{args.amount}")
        _after(c, tab, args)
    return Plan(T(f"Scroll in the tab «{tab.title}».", f"Прокрутить во вкладке «{tab.title}»."), run,
                label=f"scroll {args.direction}")


def plan_type(c, tab, args):
    text = sys.stdin.read() if args.text == "-" else args.text
    if len(text) > core.MAX_TYPE:
        raise Fail(f"text longer than {core.MAX_TYPE} characters")

    def run():
        core.failsafe(c)
        if args.into:
            el, _ = locate(tab, args.into, "edit")
            bring_into_view(tab, el)
            x, y = click_point_js(tab, el)
            mouse(tab, x, y)
            if args.clear:
                key_combo(tab, "ctrl+a")
                key_combo(tab, "Delete")
        type_text(tab, text, args.newline)
        if args.enter:
            key_combo(tab, "Return")
        core.log(f"bg type {len(text)} chars" + (f" into «{args.into}»" if args.into else ""))
        print(f"typed {len(text)} characters" + (f" into «{args.into}»" if args.into else ""))
        _after(c, tab, args)
    return Plan(T(f"Type text in the tab «{tab.title}» (background mode).",
                  f"Ввести текст во вкладке «{tab.title}» (фоновый режим)."), run, label="type")


def plan_key(c, tab, args):
    if not 1 <= args.repeat <= core.MAX_REPEAT:
        raise Fail(f"--repeat must be 1..{core.MAX_REPEAT}")
    for k in args.combos:
        core.check_combo_allowed(core.split_combo(k))
        key_events(k)  # unknown keys fail before the question, not halfway

    def run():
        for _ in range(args.repeat):
            for k in args.combos:
                core.check_paused()
                key_combo(tab, k)
        print(f"pressed {' '.join(args.combos)}" + (f" x{args.repeat}" if args.repeat > 1 else ""))
        _after(c, tab, args)
    return Plan(T(f"Press {' '.join(args.combos)} in the tab «{tab.title}».",
                  f"Нажать {' '.join(args.combos)} во вкладке «{tab.title}»."), run, label="key")


def _condition(tab, args):
    """(met, what is there now)."""
    if args.title:
        t = tab.js("document.title") or ""
        return bool(core.safe_regex(args.title).search(t)), f"title «{t}»"
    if args.stable:
        a = json.dumps(snapshot(tab)["els"])
        time.sleep(0.3)
        return json.dumps(snapshot(tab)["els"]) == a, "page"
    snap = snapshot(tab)
    vis = [e for e in snap["els"] if sp.visible_in(e, _view(snap))]
    if args.text:
        ms = sp.match(vis, args.text, args.role)
        return bool(ms), (sp.format_line(1, ms[0], lambda p: p) if ms else "no match")
    if args.gone:
        ms = sp.match(vis, args.gone, args.role)
        return not ms, (sp.format_line(1, ms[0], lambda p: p) if ms else "gone")
    if args.value:
        ms = sp.match(snap["els"], args.value[0], "edit")
        v = (ms[0].get("value") or "") if ms else ""
        return args.value[1] in v, f"value «{v}»"
    if args.focused:
        f = next((e for e in snap["els"] if e.get("focused")), None)
        ok = bool(f) and (sp._role_ok(f["role"], args.focused) or args.focused.lower() in (f["name"] or "").lower())
        return ok, (sp.format_line(1, f, lambda p: p) if f else "nothing focused")
    raise Fail("wait/expect needs --text, --gone, --title, --value, --focused or --stable")


def plan_wait(c, tab, args, default_s):
    timeout = args.timeout if args.timeout is not None else default_s

    def run():
        t0 = time.time()
        while True:
            core.check_paused()
            ok, now = _condition(tab, args)
            if ok:
                print(f"ok after {int((time.time() - t0) * 1000)} ms: {now}")
                return
            if time.time() - t0 > timeout:
                raise _not_met(f"{args.cmd}: not met after {timeout:g}s. Last seen: {now}")
            time.sleep(0.15)
    return Plan(T(f"Wait for the page in the tab «{tab.title}».", f"Дождаться страницы во вкладке «{tab.title}»."),
                run, label=args.cmd)


def plan_page(c, tab, args):
    rx = core.safe_regex(args.grep) if args.grep else None

    def run():
        snap = snapshot(tab)
        els = [e for e in snap["els"] if e["name"] or e.get("value")]
        if rx:
            els = [e for e in els if rx.search(f"{e['name']} {e.get('value') or ''}")]
        print(f"{snap['url']}\n" + _header(snap, len(els), "lines"))
        shown, footer = sp.page_of(els, getattr(args, "offset", 0), args.limit)
        for k, e in enumerate(shown, getattr(args, "offset", 0) + 1):
            print(_fmt(k, e, c, getattr(args, "full", False)) + _where(e, snap))
        if footer:
            print(footer)
    return Plan(T(f"Read the whole page in the tab «{tab.title}».", f"Прочитать всю страницу во вкладке «{tab.title}»."),
                run, label="page")


def plan_url(c, tab, args):
    def run():
        print(tab.js("location.href"))
    return Plan(T("Read the page address.", "Прочитать адрес страницы."), run, label="url")


def plan_goto(c, tab, args):
    import sc_web
    url = sc_web.normalize_url(args.url)

    def run():
        before = tab.js("location.href")
        tab.cdp("Page.navigate", url=url)
        tab.ctx = None
        t0 = time.time()
        while time.time() - t0 < args.timeout:
            core.check_paused()
            time.sleep(0.2)
            try:
                now = tab.js("[document.readyState, location.href, document.title]")
            except Fail:
                tab.ctx = None
                continue
            if now and now[0] == "complete" and now[1] != before:
                print(f"opened: {now[1]}\ntitle: {now[2]}")
                core.log(f"bg goto {url}")
                return
        print(f"opened: {url} (still loading)")
    return Plan(T(f"Open {url} in the tab «{tab.title}» (background mode).",
                  f"Открыть {url} во вкладке «{tab.title}» (фоновый режим)."), run, label=f"goto {url[:60]}")


def plan_reveal(c, tab, args):
    def run():
        el, _ = locate(tab, args.text_q, args.role, args.nth)
        r = bring_into_view(tab, el)
        print("in view: " + _fmt(1, dict(el, **{k: round(v) for k, v in r.items()}), c))
    return Plan(T(f"Scroll to «{args.text_q}».", f"Прокрутить до «{args.text_q}»."), run, label="reveal")


HIGHLIGHT_JS = r"""
((x, y, w, h, say, ms) => {
  const box = document.createElement("div");
  box.style.cssText = `position:fixed;left:${x - 4}px;top:${y - 4}px;width:${w + 8}px;height:${h + 8}px;z-index:2147483647;
    pointer-events:none;border:3px solid #ff2fd0;border-radius:8px;box-shadow:0 0 18px #ff2fd0;transition:opacity .4s`;
  if (say) {
    const t = document.createElement("div");
    t.textContent = say;
    t.style.cssText = "position:absolute;left:0;top:-30px;background:#ff2fd0;color:#fff;font:600 13px sans-serif;" +
      "padding:4px 8px;border-radius:6px;white-space:nowrap";
    box.appendChild(t);
  }
  document.documentElement.appendChild(box);
  setTimeout(() => { box.style.opacity = "0"; setTimeout(() => box.remove(), 500); }, ms);
  return true;
})(%s)
"""


def plan_highlight(c, tab, args):
    if not 0.5 <= args.seconds <= 60:
        raise Fail("--seconds must be 0.5..60")
    say = core.clean_log_text((args.say or "").strip())[:120]

    def run():
        s = _scale(c)
        if getattr(args, "text_q", None):
            el, _ = locate(tab, args.text_q, args.role, args.nth)
            r = bring_into_view(tab, el)
            x, y, w, h = r["x"], r["y"], r["w"], r["h"]
        elif args.x is not None and args.y is not None:
            w, h = (args.w or 24) / s, (args.h or 24) / s
            x, y = args.x / s, args.y / s
            if not args.w:
                x, y = x - w / 2, y - h / 2
        else:
            raise Fail("highlight needs X Y [W H] or --text 'label'")
        tab.js(HIGHLIGHT_JS % json.dumps([x, y, w, h, say, int(args.seconds * 1000)])[1:-1])
        print(f"highlighted for {args.seconds:g}s" + (f": {say}" if say else ""))
    return Plan(T(f"Highlight a place on the page in the tab «{tab.title}».",
                  f"Подсветить место на странице во вкладке «{tab.title}»."), run, label="highlight")


def plan_mark(c, tab, args):
    if not getattr(args, "text_q", None):
        raise Fail("in background mode mark needs --text 'words'")

    def run():
        el, _ = locate(tab, args.text_q, args.role, args.nth)
        bring_into_view(tab, el)
        tab.js(f"""(() => {{ const e = window.__aiScreenEls[{el['i']}]; const s = getSelection();
            s.removeAllRanges(); const r = document.createRange(); r.selectNodeContents(e); s.addRange(r); }})()""")
        print(f"selected «{el['name'][:60]}»")
    return Plan(T("Select text on the page.", "Выделить текст на странице."), run, label="mark")


def _capture(tab, region=None, max_side=MAX_SHOT_SIDE, png=False):
    vw, vh, dpr = tab.js("[innerWidth, innerHeight, devicePixelRatio]")
    x, y, w, h = region or (0, 0, vw, vh)
    k = min(1.0, max_side / max(w, h))
    shot = tab.cdp("Page.captureScreenshot", format="png" if png else "jpeg", quality=82,
                   clip={"x": x, "y": y, "width": w, "height": h, "scale": k / (dpr or 1)})
    core.makedirs(core.SHOT_DIR)
    path = os.path.join(core.SHOT_DIR, time.strftime("%H%M%S-") + f"{int(time.time() * 1000) % 1000:03d}-bg."
                        + ("png" if png else "jpg"))
    with open(path, "wb") as f:
        f.write(base64.b64decode(shot["data"]))
    os.chmod(path, 0o600)
    return path, k, (round(w * k), round(h * k)), (vw, vh)


def plan_shot(c, tab, args):
    if args.region:
        raise Fail("background mode: use `zoom X Y W H` for a part of the page")

    def run():
        path, k, size, view = _capture(tab, max_side=args.max or MAX_SHOT_SIDE, png=args.png)
        c.st["bg_scale"] = k
        c.save()
        print(f"target: tab «{tab.title}» (background mode)\nimage: {path}\n"
              f"size: {size[0]}x{size[1]} (page {view[0]}x{view[1]} px, scale {k:.3f}); pass image px to click/move")
    return Plan(T(f"Screenshot of the tab «{tab.title}» (taken by the browser, nothing is raised).",
                  f"Снимок вкладки «{tab.title}» (делает браузер, окно не поднимается)."), run, label="shot")


def plan_zoom(c, tab, args):
    def run():
        s = _scale(c)
        path, _, size, _ = _capture(tab, (args.x / s, args.y / s, args.w / s, args.h / s), max_side=args.max,
                                    png=args.png)
        print(f"image: {path}\nsize: {size[0]}x{size[1]} (shot area {args.x:g},{args.y:g} {args.w:g}x{args.h:g})")
    return Plan(T("Magnify part of the page.", "Увеличить часть страницы."), run, label="zoom")


def planner_for(c, cmd, args):
    """The background version of a step, or None to do it with the mouse and keyboard."""
    if cmd not in COMMANDS or not c.cfg.get("background_mode"):
        return None
    try:
        tgt = core.resolve_target(c)
    except Fail:
        return None
    tab = tab_for(c, tgt)
    if tab is None:
        return None
    if cmd in ("wait", "expect"):
        return plan_wait(c, tab, args, 10 if cmd == "wait" else 2)
    return globals()[f"plan_{cmd}"](c, tab, args)


def note_unavailable(c):
    """One line for the agent when the mode is on but this target cannot use it, else None."""
    if not c.cfg.get("background_mode"):
        return None
    try:
        tgt = core.resolve_target(c)
    except Fail:
        return None
    if tgt.get("kind") != "window" or not _chromium(tgt) or tab_for(c, tgt) is not None:
        return None
    return ("background mode is on, but the ai-screen extension is not connected in this browser window: "
            "working with the mouse. The user can add it: ai-screen app → Settings → Background mode")
