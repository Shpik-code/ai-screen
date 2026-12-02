"""Tests for the speed work (2026-11-27): fewer stale looks, honest 'no text' diagnosis."""

import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import screenctl  # noqa: E402
import sc_images  # noqa: E402
import sc_text  # noqa: E402
from sc_core import Plan  # noqa: E402
from test_core import StateDirCase  # noqa: E402


class BatchShotWaitsForTheScreenTest(StateDirCase):
    """A shot right after typing must not show the field as it was before the keys arrived."""

    def run_batch(self, text):
        events = []

        def planner(name):
            return lambda c, a: Plan(name, lambda: events.append(name), label=name)

        fake = {k: planner(k) for k in screenctl.PLANNERS}
        with mock.patch.object(screenctl, "PLANNERS", fake), \
                mock.patch.object(screenctl, "gate", lambda c, plans: None), \
                mock.patch.object(screenctl, "touch_active", lambda c: None), \
                mock.patch.object(screenctl, "finish_grant", lambda c: None), \
                mock.patch.object(screenctl, "resolve_target", lambda c: {"kind": "window"}), \
                mock.patch.object(sc_images, "wait_stable",
                                  lambda c, r, ms: (events.append(f"settle{ms}"), (300, True))[1]), \
                mock.patch.object(sys, "stdin", io.StringIO(text)), \
                mock.patch("sys.stdout", io.StringIO()):
            screenctl.cmd_batch(self.ctx(), None, screenctl.build_parser())
        return events

    def test_shot_after_typing_waits(self):
        self.assertEqual(self.run_batch("key ctrl+a\ntype 'abc'\nshot\n"), ["key", "type", "settle1500", "shot"])

    def test_check_in_between_keeps_the_wait(self):
        self.assertEqual(self.run_batch("click 10 20\nexpect --text x\nzoom 0 0 50 50\n"),
                         ["click", "expect", "settle1500", "zoom"])

    def test_no_wait_without_an_action(self):
        self.assertEqual(self.run_batch("shot\nshot\n"), ["shot", "shot"])


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop setup")
class WhyUnreadableTest(StateDirCase):
    def tips(self, t, need, ocr, offer="declined", flag=False):
        import sc_setup
        with mock.patch.object(sc_text.core, "IS_WIN", False), \
                mock.patch.object(sc_text.sp, "backend", lambda: object()), \
                mock.patch.object(sc_setup, "missing", lambda: need), \
                mock.patch.object(sc_setup, "started_with_flag", lambda pid: flag), \
                mock.patch.object(sc_setup, "offer_browser_text", lambda force=False: offer), \
                mock.patch("sc_ocr.ensure", lambda log=None: ocr):
            return " ".join(sc_text.why_unreadable(self.ctx(), t))

    def test_every_browser_gets_the_page_text_offer_not_canvas(self):
        for cls, need in (("firefox", ["desktop"]), ("Google-chrome", ["chromium"]), ("Yandex-browser", ["chromium"])):
            tips = self.tips({"kind": "window", "class": cls, "title": "page"}, need, None, offer="enabled")
            self.assertIn("ENABLED", tips, cls)
            self.assertIn("tesseract-ocr", tips, cls)

    def test_chromium_started_before_the_launcher_fix_asks_for_restart(self):
        tips = self.tips({"kind": "window", "class": "Yandex-browser", "title": "x"}, [], "tesseract")
        self.assertIn("--force-renderer-accessibility", tips)

    def test_a_real_canvas_app_with_ocr_has_no_tips(self):
        self.assertEqual(self.tips({"kind": "window", "class": "mygame", "title": "Game"}, ["desktop"], "tesseract"), "")


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop setup")
class BrowserTextOfferTest(StateDirCase):
    """The desktop changes only after the user's yes, and a no is not asked again."""

    def setUp(self):
        super().setUp()
        import sc_setup
        self.s = sc_setup
        self.calls = []
        self.p = [mock.patch.object(sc_setup, "IS_LINUX", True),
                  mock.patch.object(sc_setup, "missing", lambda: ["desktop", "chromium"]),
                  mock.patch.object(sc_setup, "set_desktop_switch", lambda on: self.calls.append(("switch", on))),
                  mock.patch.object(sc_setup, "install_launchers", lambda: self.calls.append("launchers"))]
        [x.start() for x in self.p]

    def tearDown(self):
        [x.stop() for x in self.p]
        super().tearDown()

    def test_no_is_remembered(self):
        with mock.patch("sc_confirm.ask", lambda *a, **k: (False, "zenity")):
            self.assertEqual(self.s.offer_browser_text(), "declined")
        with mock.patch("sc_confirm.ask", lambda *a, **k: self.fail("asked twice")):
            self.assertEqual(self.s.offer_browser_text(), "asked-before")
        self.assertEqual(self.calls, [])

    def test_yes_switches_both_on(self):
        with mock.patch("sc_confirm.ask", lambda *a, **k: (True, "zenity")):
            self.assertEqual(self.s.offer_browser_text(), "enabled")
        self.assertEqual(self.calls, [("switch", True), "launchers"])


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop setup")
class ChromiumLaunchersTest(unittest.TestCase):
    DESKTOP = ("[Desktop Entry]\nName=Yandex\nExec=/usr/bin/yandex-browser-stable %U\nCategories=Network;WebBrowser;\n"
               "[Desktop Action new-private-window]\nExec=/usr/bin/yandex-browser-stable --incognito\n")

    def setUp(self):
        import tempfile
        import sc_setup
        self.s = sc_setup
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "sys", "applications"))
        os.makedirs(os.path.join(self.d, "user", "applications"))
        for name in ("yandex-browser.desktop", "google-chrome.desktop"):
            with open(os.path.join(self.d, "sys", "applications", name), "w") as f:
                f.write(self.DESKTOP)
        self.env = mock.patch.dict(os.environ, {"XDG_DATA_DIRS": os.path.join(self.d, "sys"),
                                                "XDG_DATA_HOME": os.path.join(self.d, "user")})
        self.env.start()
        self.sp = mock.patch.object(sc_setup, "system_apps_dirs", lambda: [os.path.join(self.d, "sys", "applications")])
        self.sp.start()

    def tearDown(self):
        self.sp.stop()
        self.env.stop()
        import shutil
        shutil.rmtree(self.d)

    def test_flag_on_every_exec_and_users_own_launcher_kept(self):
        own = os.path.join(self.d, "user", "applications", "google-chrome.desktop")
        with open(own, "w") as f:
            f.write("[Desktop Entry]\nExec=my-own-chrome\n")
        with mock.patch.object(self.s.subprocess, "run"), mock.patch.object(self.s.core, "log"):
            self.assertEqual(self.s.install_launchers(), ["yandex-browser.desktop"])
            body = open(os.path.join(self.d, "user", "applications", "yandex-browser.desktop")).read()
            self.assertEqual(body.count("--force-renderer-accessibility"), 2)
            self.assertIn("Exec=/usr/bin/yandex-browser-stable --force-renderer-accessibility %U", body)
            self.assertEqual(open(own).read(), "[Desktop Entry]\nExec=my-own-chrome\n")
            gone = self.s.remove_launchers()
        self.assertEqual([os.path.basename(p) for p in gone], ["yandex-browser.desktop"])
        self.assertTrue(os.path.exists(own))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop setup")
class OcrFetchTest(unittest.TestCase):
    def test_a_failed_fetch_is_not_retried_on_every_call(self):
        import tempfile
        import sc_ocr
        d = tempfile.mkdtemp()
        runs = []

        def fake_run(cmd, *a, **k):
            runs.append(cmd[0])
            raise OSError("offline")
        with mock.patch.object(sc_ocr, "LOCAL_DIR", os.path.join(d, "tesseract")), \
                mock.patch.object(sc_ocr, "available", lambda: None), \
                mock.patch.object(sc_ocr, "IS_WIN", False), \
                mock.patch.object(sc_ocr.shutil, "which", lambda n: "/usr/bin/" + n), \
                mock.patch.object(sc_ocr.subprocess, "run", fake_run):
            self.assertIsNone(sc_ocr.ensure())
            self.assertIsNone(sc_ocr.ensure())
        self.assertEqual(len(runs), 1)
        self.assertTrue(os.path.exists(os.path.join(d, "tesseract.failed")))


class CoveredClickTest(unittest.TestCase):
    """A tab half under the strip's scroll arrow, as in Firefox on 2026-11-27: the click must land on the tab."""

    def test_click_avoids_the_arrow_and_the_close_button(self):
        import sc_perceive as sp
        tab = {"name": "Мессенджер", "role": "tabitem", "x": -60, "y": 1, "w": 200, "h": 29}
        arrow = {"name": "Прокрутить назад", "role": "button", "x": 0, "y": 1, "w": 23, "h": 29}
        close = {"name": "Закрыть вкладку", "role": "button", "x": 115, "y": 8, "w": 16, "h": 16}
        label = {"name": "Мессенджер", "role": "text", "x": -40, "y": 8, "w": 120, "h": 16}
        strip = {"name": "Вкладки", "role": "toolbar", "x": 0, "y": 0, "w": 1500, "h": 31}
        window = {"x": 0, "y": 0, "w": 1500, "h": 900}
        tab["covers"] = sp.covers(tab, [strip, tab, arrow, close, label])
        self.assertEqual(len(tab["covers"]), 2)  # the label and the strip are not controls over the tab
        x, y = sp.click_point(tab, window)
        for r in (arrow, close):
            self.assertFalse(r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"], (x, y, r["name"]))
        self.assertTrue(0 <= x < 140)

    def test_uncovered_element_keeps_its_centre(self):
        import sc_perceive as sp
        el = {"role": "button", "x": 100, "y": 100, "w": 40, "h": 20}
        self.assertEqual(sp.click_point(dict(el, covers=[]), {"x": 0, "y": 0, "w": 500, "h": 500}), (120, 110))


class SelectByTabTest(StateDirCase):
    """`select window Мессенджер` while another tab is in front: the window is found by its background tab."""

    def test_background_tab_found(self):
        import sc_actions
        be = mock.Mock()
        be.clients.return_value = [7]
        be.describe.return_value = {"title": "Хабр — Mozilla Firefox", "class": "firefox"}
        c = mock.Mock(be=be)
        mod = mock.Mock()
        mod.tabs.return_value = [{"name": "Хабр", "selected": True}, {"name": "Мессенджер", "selected": False}]
        with mock.patch("sc_perceive.backend", return_value=mod):
            self.assertEqual(sc_actions._find_window(c, "Мессенджер"), (7, "Мессенджер"))
            self.assertEqual(sc_actions._find_window(c, "Хабр"), (7, None))  # the title wins: no switch
            with self.assertRaises(sc_actions.Fail):
                sc_actions._find_window(c, "Почта")


class WheelTagsTest(unittest.TestCase):
    """Bare Linux: Pillow/python-xlib come from PyPI, so the wheel must match this Python and glibc."""

    def test_tags(self):
        import sc_deps
        fits = lambda f: sc_deps.wheel_fits(f, py=(3, 12), glibc=(2, 39), arch="x86_64")  # noqa: E731
        self.assertTrue(fits("pillow-13.0.0-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"))
        self.assertTrue(fits("python_xlib-0.33-py2.py3-none-any.whl"))
        self.assertFalse(fits("pillow-13.0.0-cp313-cp313-manylinux_2_28_x86_64.whl"))      # other Python
        self.assertFalse(fits("pillow-13.0.0-cp312-cp312-manylinux_2_41_x86_64.whl"))      # newer glibc
        self.assertFalse(fits("pillow-13.0.0-cp312-cp312-manylinux_2_28_aarch64.whl"))     # other CPU
        self.assertFalse(fits("pillow-13.0.0-cp312-cp312-musllinux_1_2_x86_64.whl"))
        self.assertTrue(fits("x-1.0-cp38-abi3-manylinux2014_x86_64.whl"))


if __name__ == "__main__":
    unittest.main()
