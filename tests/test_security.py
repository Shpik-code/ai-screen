"""Tests for the security review fixes (2026-11-27)."""

import os
import stat
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)

import sc_core as core  # noqa: E402
import sc_web  # noqa: E402
from sc_common import Fail  # noqa: E402
from test_core import StateDirCase  # noqa: E402
from test_web import BAR, DOC  # noqa: E402


def window(cls, title="page"):
    return {"kind": "window", "id": 1, "class": cls, "title": title, "x": 0, "y": 0, "w": 800, "h": 600}


class GotoOnlyInBrowsersTest(StateDirCase):
    """goto types an address and presses Enter: never into a terminal (https://x/$(cmd) would run)."""

    def test_terminal_is_refused_even_with_a_url_looking_field(self):
        c = self.ctx()
        for cls in ("Alacritty", "gnome-terminal-server", "WindowsTerminal.exe", "putty.exe", "WinBox"):
            with self.assertRaises(Fail, msg=cls):
                sc_web.ensure_browser(c, window(cls, "root@host: ~"), [BAR, DOC])

    def test_window_without_address_bar_that_is_not_a_browser(self):
        with self.assertRaises(Fail):
            sc_web.ensure_browser(self.ctx(), window("code", "notes.md - Visual Studio Code"), [])

    def test_browsers_pass(self):
        c = self.ctx()
        sc_web.ensure_browser(c, window("firefox", "Windows Terminal docs — Mozilla Firefox"), [])
        sc_web.ensure_browser(c, window("Yandex-browser"), [])
        sc_web.ensure_browser(c, window("someapp"), [BAR, DOC])  # the tree shows a browser address bar


class KeyDenyListTest(unittest.TestCase):
    def refused(self, combo):
        with self.assertRaises(Fail, msg=combo):
            core.check_combo_allowed(core.split_combo(combo))

    def test_session_and_shell_combos_are_refused(self):
        for combo in ("ctrl+alt+BackSpace", "ctrl+alt+F3", "ctrl+alt+F12", "alt+F2", "ctrl+alt+t", "ctrl+alt+l",
                      "ctrl+alt+Left", "alt+space", "Control_R+Alt_R+BackSpace", "XF86PowerOff", "XF86LogOff",
                      "super+e", "win"):
            self.refused(combo)

    def test_everyday_keys_stay_allowed(self):
        for combo in ("ctrl+a", "ctrl+l", "Escape", "F5", "Tab", "shift+Tab", "ctrl+shift+t", "BackSpace",
                      "ctrl+BackSpace", "alt+Left", "F2"):
            core.check_combo_allowed(core.split_combo(combo))


class ConfigPathTest(unittest.TestCase):
    def test_a_swapped_config_cannot_turn_the_safeguards_off(self):
        """SCREENCTL_CONFIG may point anywhere (pip/uvx installs); no file can switch off the question,
        the frame or the stop hotkey."""
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"confirm": "never", "overlay": False, "app_prompts": False}, f)
        env = dict(os.environ, SCREENCTL_CONFIG=f.name)
        code = "import sc_core, json; c = sc_core.load_config(); print(json.dumps([c['confirm'], c['overlay'], c['app_prompts']]))"
        out = subprocess.run([sys.executable, "-c", code], cwd=SCRIPTS, env=env, capture_output=True,
                             text=True, check=True).stdout.strip()
        os.remove(f.name)
        self.assertEqual(json.loads(out), ["each", True, True])


@unittest.skipIf(sys.platform == "win32", "POSIX permissions")
class StateDirPermissionsTest(StateDirCase):
    def test_existing_open_folder_and_files_become_private(self):
        shots = os.path.join(self.tmp, "shots")
        os.makedirs(shots)
        shot = os.path.join(shots, "1-shot.jpg")
        log = os.path.join(self.tmp, "actions.log")
        for p in (shot, log):
            with open(p, "w") as f:
                f.write("x")
            os.chmod(p, 0o664)
        os.chmod(self.tmp, 0o775)
        os.chmod(shots, 0o775)
        old = os.umask(0o022)
        try:
            core.harden_state_dir()
            self.assertEqual(stat.S_IMODE(os.stat(self.tmp).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(shots).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(shot).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
            with open(os.path.join(self.tmp, "new.txt"), "w") as f:
                f.write("x")
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.tmp, "new.txt")).st_mode), 0o600)
        finally:
            os.umask(old)


class PanelSerializesDisplayCallsTest(StateDirCase):
    """The app's request threads must not use the one display connection at the same time."""

    def test_no_two_threads_inside_the_backend_at_once(self):
        import sc_ui
        from test_core import FakeBackend

        class CountingBackend(FakeBackend):
            inside, peak, lock = 0, 0, threading.Lock()

            def clients(self):
                cls = CountingBackend
                with cls.lock:
                    cls.inside += 1
                    cls.peak = max(cls.peak, cls.inside)
                time.sleep(0.02)
                with cls.lock:
                    cls.inside -= 1
                return []

            def active(self):
                return 0

        with mock.patch.object(sc_ui.core, "get_backend", CountingBackend):
            panel = sc_ui.Panel(1)
            threads = [threading.Thread(target=panel.windows) for _ in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(CountingBackend.peak, 1)


if __name__ == "__main__":
    unittest.main()
