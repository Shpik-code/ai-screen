"""One-time setup that makes windows readable as text, so the agent does not work from images.

- OCR: on Linux tesseract is fetched without root (sc_ocr.ensure); Windows has its own OCR.
- Browser page text on Linux (measured 2026-11-27):
  * Firefox shows its page to AT-SPI once the desktop accessibility switch
    (org.gnome.desktop.interface toolkit-accessibility) is on — even a running Firefox picks it up.
  * Chrome, Chromium, Yandex Browser, Brave, Opera, Vivaldi, Edge ignore that switch and the
    ACCESSIBILITY_ENABLED variable; only --force-renderer-accessibility works. It is added through
    user copies of their menu launchers (~/.local/share/applications, same file name, so they win
    over the system ones), marked with X-AI-Screen so `setup --off` removes exactly those.
  Both change the user's desktop, so they happen only after the user's yes in a dialog, and the
  answer is remembered: the user is not asked again.
On Windows browsers answer UI Automation by themselves: nothing to set up.
"""

import glob
import os
import re
import subprocess
import sys

import sc_core as core

BROWSER_RE = re.compile(r"firefox|librewolf|waterfox|floorp|thunderbird|chrom|yandex|brave|opera|vivaldi|"
                        r"msedge|microsoft-edge", re.I)
CHROMIUM_RE = re.compile(r"chrom|yandex|brave|opera|vivaldi|msedge|microsoft-edge", re.I)
FLAG = "--force-renderer-accessibility"
MARK = "X-AI-Screen-Accessibility=true"
SCHEMA, KEY = "org.gnome.desktop.interface", "toolkit-accessibility"
IS_LINUX = sys.platform.startswith(("linux", "freebsd", "openbsd"))


def _answer_file():
    return os.path.join(core.STATE_DIR, "browser-a11y.answer")


def user_apps_dir():
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications")


def system_apps_dirs():
    dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    return [os.path.join(d, "applications") for d in dirs if d] + ["/var/lib/snapd/desktop/applications"]


def is_browser(tgt):
    return bool(BROWSER_RE.search(f"{tgt.get('class') or ''} {tgt.get('title') or ''}"))


def is_chromium(tgt):
    return bool(CHROMIUM_RE.search(f"{tgt.get('class') or ''} {tgt.get('title') or ''}"))


def chromium_launchers():
    """System .desktop files of Chromium-family browsers: {file name: path}."""
    out = {}
    for d in reversed(system_apps_dirs()):  # earlier XDG dirs win
        for p in glob.glob(os.path.join(d, "*.desktop")):
            name = os.path.basename(p)
            if not CHROMIUM_RE.search(name):
                continue
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    body = f.read()
            except OSError:
                continue
            if re.search(r"^Exec=", body, re.M) and ("WebBrowser" in body or "x-scheme-handler/http" in body):
                out[name] = p
    return out


def _ours(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return MARK in f.read()
    except OSError:
        return False


def desktop_switch():
    """True/False for the desktop switch, None where it does not apply or cannot be read."""
    if not IS_LINUX:
        return None
    try:
        out = subprocess.run(["gsettings", "get", SCHEMA, KEY], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {"true": True, "false": False}.get(out.strip())


def missing():
    """What is still off: "desktop" (Firefox) and/or "chromium" (launchers without the flag)."""
    if not IS_LINUX:
        return []
    need = []
    if desktop_switch() is False:
        need.append("desktop")
    user = user_apps_dir()
    if any(not os.path.exists(os.path.join(user, n)) for n in chromium_launchers()):
        need.append("chromium")
    return need


def add_flag(body):
    """The launcher with the flag after the program on every Exec= line, and our mark."""
    def fix(m):
        line = m.group(0)
        if FLAG in line:
            return line
        prog, _, rest = line[len("Exec="):].partition(" ")
        return f"Exec={prog} {FLAG}" + (f" {rest}" if rest else "")
    body = re.sub(r"^Exec=.*$", fix, body, flags=re.M)
    return re.sub(r"^\[Desktop Entry\]$", "[Desktop Entry]\n" + MARK, body, count=1, flags=re.M)


def install_launchers():
    user = user_apps_dir()
    os.makedirs(user, exist_ok=True)
    done = []
    for name, src in chromium_launchers().items():
        dst = os.path.join(user, name)
        if os.path.exists(dst):  # the user's own launcher (or ours already): never overwritten
            continue
        with open(src, encoding="utf-8", errors="replace") as f:
            body = add_flag(f.read())
        with open(dst, "w", encoding="utf-8") as f:
            f.write(body)
        done.append(name)
    if done:
        subprocess.run(["update-desktop-database", user], capture_output=True)
        core.log(f"setup: launchers with {FLAG}: {', '.join(done)}")
    return done


def remove_launchers():
    user = user_apps_dir()
    gone = [p for p in glob.glob(os.path.join(user, "*.desktop")) if _ours(p)]
    for p in gone:
        os.remove(p)
    if gone:
        core.log(f"setup: removed launchers {', '.join(os.path.basename(p) for p in gone)}")
    return gone


def set_desktop_switch(on):
    subprocess.run(["gsettings", "set", SCHEMA, KEY, "true" if on else "false"], check=True, timeout=5)
    core.log(f"setup: desktop accessibility switch turned {'on' if on else 'off'}")


def previous_answer():
    try:
        with open(_answer_file()) as f:
            return f.read().strip()
    except OSError:
        return ""


def offer_browser_text(force=False):
    """Ask the user once. Returns "on", "enabled", "declined", "asked-before" or "n/a"."""
    if not IS_LINUX:
        return "n/a"
    need = missing()
    if not need:
        return "on"
    if previous_answer() == "no" and not force:
        return "asked-before"
    import sc_confirm
    what = []
    if "desktop" in need:
        what.append("• включится системная настройка «доступность» — для Firefox, сразу, без перезапуска")
    if "chromium" in need:
        what.append(f"• Chrome / Яндекс Браузер в меню будут запускаться с флагом {FLAG} — после "
                    "одного перезапуска браузера (страницы рисуются чуть медленнее)")
    ok, _ = sc_confirm.ask(
        "ai-screen: читать текст страниц в браузере",
        "Разрешить агенту читать текст страниц в браузерах?\n\nБез этого он работает только по снимкам "
        "экрана — в несколько раз медленнее.\n\n" + "\n".join(what) + "\n\nВыключить: screenctl setup --off",
        timeout=120)
    core.makedirs(core.STATE_DIR)
    with open(_answer_file(), "w") as f:
        f.write("yes" if ok else "no")
    if not ok:
        core.log("setup: the user declined browser page text")
        return "declined"
    if "desktop" in need:
        set_desktop_switch(True)
    if "chromium" in need:
        install_launchers()
    return "enabled"


def started_with_flag(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return FLAG.encode() in f.read()
    except (OSError, TypeError):
        return None


def report(outcome):
    return {
        "on": "browser page text: on",
        "enabled": "browser page text: ENABLED by the user just now — Firefox reads at once; Chrome/Yandex: "
                   "ask the user to close the browser completely and open it again from the menu, then `see`",
        "declined": "browser page text: the user declined — work from images (few rounds)",
        "asked-before": "browser page text: the user declined earlier; `screenctl setup` asks again",
        "n/a": "browser page text: nothing to set up on this system",
    }[outcome]


def run_setup(off=False):
    import sc_ocr
    if off:
        if desktop_switch():
            set_desktop_switch(False)
        gone = remove_launchers()
        print(f"browser page text: off ({len(gone)} launcher(s) removed; restart the browsers)")
        return
    how = sc_ocr.ensure(core.log)
    print(f"ocr: {how or 'NOT AVAILABLE — install tesseract-ocr tesseract-ocr-rus with the package manager'}")
    print(report(offer_browser_text(force=True)))
