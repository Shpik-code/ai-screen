"""The gate: nothing touches the screen until the person at the machine allows it.

Asks in the ai-screen app (or a native dialog when the app cannot be shown), keeps the
one-time grant for the window/monitor/screen the user allowed, and marks a request as
open so no screenctl process can click its own permission dialog.
"""

import json
import os
import sys
import time


import sc_core as core
from sc_i18n import T
from sc_common import Denied, Fail

REQUEST_FILE, ANSWER_FILE, APP_ALIVE = core.REQUEST_FILE, core.ANSWER_FILE, core.APP_ALIVE
APP_RACE_S = 5  # an app gone this soon after the question was closing by itself, not closed by the user


def hotkey_text(cfg):
    import sc_overlay
    return sc_overlay.hotkey_label(cfg.get("stop_hotkey", "ctrl+alt+q"))


class asking:
    """Marks a permission request as on screen: input from any screenctl process is refused meanwhile."""

    def __init__(self, timeout_s):
        self.path = os.path.join(core.ASKING_DIR, str(os.getpid()))
        self.until = time.time() + timeout_s + 15

    def __enter__(self):
        core.makedirs(core.ASKING_DIR)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(str(self.until))
        return self

    def __exit__(self, *_):
        try:
            os.remove(self.path)
        except OSError:
            pass


def auto_approves(c):
    """Will an action on the current target pass without a question (a live grant covers it)?"""
    grant = c.st.get("grant") or {}
    return (c.cfg["confirm"] in ("session", "window") and grant.get("until", 0) > time.time()
            and not core.is_paused() and core.grant_covers(c, grant, c.st.get("target")))


def gate(c, plans, allow_paused=False):
    """Ask the person at this machine. Raises Denied unless they allow it."""
    # a stop ends the agent's work at once (running steps check it); a new command after it does not
    # fail: it asks the user again, and their "Allow" lifts the stop
    stopped = None if allow_paused else core.pause_info()
    cfg = c.cfg
    now = time.time()
    grant = c.st.get("grant") or {}
    is_select = any(p.select for p in plans)
    resume = any(p.label in ("resume", "ui") for p in plans)
    granted = cfg["confirm"] in ("session", "window") and grant.get("until", 0) > now and not core.is_paused()
    if granted and not is_select and core.grant_covers(c, grant, c.st.get("target")):
        log_auto(cfg["confirm"], plans)
        c.approved_by = "grant"
        return
    # access to the whole screen (or a monitor) already includes the windows on it:
    # switching to one of them is not a new question
    if granted and is_select and not resume:
        new = next((p.target for p in plans if p.target), None)
        scope = grant.get("scope") or grant.get("target") or {}
        if (new and core.grant_covers(c, grant, new)) or (new is None and scope.get("kind") == "screen"):
            core.log("auto-approved, inside the granted " + scope.get("kind", "?") + ": "
                     + "; ".join(p.label for p in plans))
            c.st["grant_transfer"] = True
            c.approved_by = "grant"
            return
    body, points = describe(plans)
    if stopped:
        body = T(f"You stopped the agent {core.pause_reason(stopped)}. It asks to go on; if you allow, the stop "
                 "is lifted.\n\n",
                 f"Вы остановили агента {pause_reason_ru(stopped)}. Он просит продолжить; если разрешите, "
                 "остановка снимется.\n\n") + body
    base_body = body
    if cfg["confirm"] == "session":
        body += T(f"\n\nSession mode: if you allow, for {cfg['session_minutes']} min the agent can take "
                  "screenshots and act in this target without asking again.",
                  f"\n\nРежим «сессия»: при согласии агент {cfg['session_minutes']} мин сможет делать снимки "
                  "и действия в этой цели без новых вопросов.")
    elif cfg["confirm"] == "window" and not resume:
        body += T("\n\nIf you allow, the agent can work in this target without asking again: look, move the "
                  "mouse, click, select text and type — until it finishes or you press "
                  f"{hotkey_text(cfg)}. A frame around the target shows that access is open.",
                  "\n\nЕсли разрешите, агент сможет работать в этой цели без новых вопросов: смотреть, водить "
                  "мышью, кликать, выделять текст и печатать — пока не закончит или пока вы не нажмёте "
                  f"{hotkey_text(cfg)}. Рамка вокруг цели показывает, что доступ открыт.")
    if not allow_paused:
        core.corner_failsafe(c)
    req_target = next((p.target for p in plans if p.target), None)
    if req_target is None and not any(p.label == "select pick" for p in plans):
        req_target = c.st.get("target") or {"kind": "screen"}
    rect = core.target_rect_of(c, req_target)
    close_marker = c.be.marker(points) if points else (lambda: None)
    close_outline = c.be.outline(rect) if rect and hasattr(c.be, "outline") else (lambda: None)
    try:
        with asking(cfg["dialog_timeout_s"]):
            ok, how = ask_in_app(c, plans, base_body, req_target, rect)
            if ok is None:  # the app could not be shown: fall back to a plain dialog
                import sc_confirm
                import sc_images
                ok, how = sc_confirm.ask(T("AI agent asks for a screen action", "ИИ-агент просит действие на экране"), body,
                                         sc_images.preview_for(c, points), cfg["dialog_timeout_s"],
                                         dialog_hint(c, points))
    finally:
        close_marker()
        close_outline()
    core.log(f"{'APPROVED' if ok else 'DENIED'} via {how}: " + "; ".join(p.label for p in plans))
    if not ok:
        raise Denied("DENIED by the user (or no answer in time). Do not retry the same action; "
                     "ask the user in chat what they want instead.")
    c.approved_by = "user"
    if stopped and core.is_paused():
        core.set_paused(False, "allowed again")
        core.log("the user allowed the agent to go on: the stop is lifted")
        c.st["paused"] = False
    time.sleep(0.25)  # let the dialog vanish before anything is captured
    if cfg["confirm"] in ("session", "window") and not resume:
        c.st["grant_pending"] = True


def pause_reason_ru(info):
    how = {"hotkey": "горячей клавишей", "panel": "кнопкой «Стоп-кран» в приложении"}.get(info.get("who"), "")
    since = info.get("since")
    if not since:
        return how
    mins = int(max(0, time.time() - since) // 60)
    ago = f"{mins} мин" if mins < 60 else (f"{mins // 60} ч {mins % 60} мин" if mins < 2880 else f"{mins // 1440} дн.")
    t = time.localtime(since)  # ASCII formats only: strftime fails on Cyrillic on Windows with Python 3.9
    return f"{how} {time.strftime('%d.%m', t)} в {time.strftime('%H:%M', t)} ({ago} назад)".strip()


def log_auto(mode, plans):
    core.log(f"auto-approved by {mode} grant: " + "; ".join(p.label for p in plans))


def describe(plans):
    if len(plans) == 1:
        return plans[0].text, plans[0].points
    body = T("Do in order:\n\n", "Выполнить по порядку:\n\n") + "\n".join(f"{i}. {p.text}" for i, p in enumerate(plans, 1))
    return body, [pt for p in plans for pt in p.points]


def app_alive():
    try:
        return time.time() - os.stat(APP_ALIVE).st_mtime < 2.5
    except OSError:
        return False


def spawn_app():
    import subprocess
    cmd = [sys.executable, os.path.join(core.HERE, "screenctl.py"), "_app", "--agent"]
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "cwd": core.HERE}
    if core.IS_WIN:
        exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(exe):
            cmd[0] = exe
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)


def _target_title(c, target):
    if not target:
        return None
    try:
        return core.target_name(core.resolve_target(core.probe_ctx(c, target)))
    except Fail:
        return None


def ask_in_app(c, plans, body, target, rect):
    """Put the request in front of the user inside the ai-screen app and wait for the answer.

    Returns (True/False, how), or (None, why) when the app cannot be shown, so the caller
    falls back to a plain dialog. A crashed or closed app counts as "no".
    """
    cfg = c.cfg
    if not app_alive():
        import sc_app
        if not sc_app.available():
            return None, "app window not installed"  # the plain dialog asks instead
    access = any(p.select for p in plans) and not any(p.label == "resume" for p in plans)
    req = {"id": f"{time.time():.6f}-{os.getpid()}", "kind": "access" if access else "action",
           "body": body, "target": target, "target_name": _target_title(c, target), "rect": rect,
           "mode": cfg["confirm"], "created": time.time(), "timeout": cfg["dialog_timeout_s"],
           "hotkey": hotkey_text(cfg), "pick": any(p.label == "select pick" for p in plans)}
    core.makedirs(core.STATE_DIR)
    try:
        os.remove(ANSWER_FILE)
    except OSError:
        pass
    tmp = f"{REQUEST_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(req, f, ensure_ascii=False)
    os.replace(tmp, REQUEST_FILE)

    def clear():
        for path in (REQUEST_FILE, ANSWER_FILE):
            try:
                os.remove(path)
            except OSError:
                pass

    try:
        if not app_alive():
            spawn_app()  # a running app brings itself to the front when it sees the request
        t0 = time.time()
        while not app_alive():
            if time.time() - t0 > 12:
                clear()
                return None, "app did not start"
            time.sleep(0.2)
        deadline = req["created"] + req["timeout"]
        respawned = False
        while time.time() < deadline:
            try:
                with open(ANSWER_FILE, encoding="utf-8") as f:
                    ans = json.load(f)
                if ans.get("id") == req["id"]:
                    clear()
                    return bool(ans.get("ok")), "ai-screen app"
            except (OSError, ValueError):
                pass
            if not app_alive():
                if not respawned and time.time() - req["created"] < APP_RACE_S:
                    # it was closing on its own (the agent's last session ended) just as we asked
                    respawned = True
                    spawn_app()
                    t1 = time.time()
                    while not app_alive() and time.time() - t1 < 12:
                        time.sleep(0.2)
                    continue
                clear()
                return False, "ai-screen app closed"
            if core.is_paused() and not any(p.label in ("resume", "ui") for p in plans):
                clear()
                return False, "stopped while asking"
            time.sleep(0.15)
        clear()
        return False, "ai-screen app (no answer)"
    except BaseException:
        clear()
        raise


def dialog_hint(c, points):
    """Monitor rect where the dialog should appear: the one the action happens on."""
    mons = c.be.monitors()
    if points:
        px, py = points[0]
    else:
        try:
            t = core.resolve_target(c)
            px, py = t["x"] + t["w"] // 2, t["y"] + t["h"] // 2
        except Fail:
            px, py = c.be.pointer()
    for m in mons:
        if m["x"] <= px < m["x"] + m["w"] and m["y"] <= py < m["y"] + m["h"]:
            return m["x"], m["y"], m["w"], m["h"]
    m = next((m for m in mons if m["primary"]), mons[0])
    return m["x"], m["y"], m["w"], m["h"]


def finish_grant(c):
    if c.cfg["confirm"] not in ("session", "window") or core.is_paused():
        c.st.pop("grant_pending", None)
        return
    minutes = c.cfg["session_minutes"] if c.cfg["confirm"] == "session" else c.cfg["overlay_idle_minutes"]
    if c.st.pop("grant_pending", False):
        key = core.target_key(c.st.get("target"))
        # scope: what the user actually allowed; target: where the agent is working right now
        c.st["grant"] = {"target": key, "scope": key, "until": time.time() + 60 * minutes}
        c.save()
    elif c.st.pop("grant_transfer", False) and c.st.get("grant"):
        c.st["grant"]["target"] = core.target_key(c.st.get("target"))
        c.st["grant"]["until"] = time.time() + 60 * minutes
        c.save()
