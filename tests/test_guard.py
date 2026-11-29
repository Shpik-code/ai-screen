"""Only a real person may answer a permission request: synthetic input must never turn into "Allow".

The X11 test at the bottom runs for real under Xvfb + xdotool (CI sets AI_SCREEN_X11_GUARD_TEST=1).
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import sc_core as core  # noqa: E402
import sc_guard  # noqa: E402
from test_core import StateDirCase  # noqa: E402


class FakeGuard:
    def __init__(self, ok=True, injected=False):
        self.ok, self._injected = ok, injected

    def injected(self):
        return self._injected


class RawEventParsing(unittest.TestCase):
    def test_reads_device_and_source_from_unparsed_raw_event(self):
        data = struct.pack("=HIIHHI", 4, 123456, 1, 5, 0, 0) + b"\0" * 8
        self.assertEqual(sc_guard.raw_source(data), (4, 5))

    def test_parsed_event_object_is_accepted(self):
        self.assertEqual(sc_guard.raw_source(SimpleNamespace(deviceid=2, sourceid=9)), (2, 9))

    def test_short_data_is_not_a_device(self):
        self.assertEqual(sc_guard.raw_source(b"\x01\x02"), (None, None))

    def test_finds_only_xtest_devices(self):
        devs = [SimpleNamespace(deviceid=2, name=b"Virtual core pointer"),
                SimpleNamespace(deviceid=4, name=b"Virtual core XTEST pointer"),
                SimpleNamespace(deviceid=5, name="Virtual core XTEST keyboard"),
                SimpleNamespace(deviceid=9, name=b"Logitech USB Receiver")]
        self.assertEqual(sc_guard.xtest_devices(devs), {4, 5})


class ConfirmDialog(unittest.TestCase):
    def run_ask(self, guard, approved=True):
        blocker = mock.MagicMock()
        blocker.__enter__.return_value = guard
        import sc_confirm
        with mock.patch.object(sc_guard, "block_injected_input", return_value=blocker), \
                mock.patch.object(sc_confirm, "_ask", return_value=(approved, "tkinter")):
            return sc_confirm.ask("t", "x")

    def test_real_click_approves(self):
        self.assertEqual(self.run_ask(FakeGuard()), (True, "tkinter"))

    def test_synthetic_input_turns_allow_into_deny(self):
        ok, why = self.run_ask(FakeGuard(injected=True))
        self.assertFalse(ok)
        self.assertIn("synthetic", why)

    def test_no_guard_no_dialog(self):
        self.assertEqual(self.run_ask(FakeGuard(ok=False))[0], False)


class PanelAnswer(StateDirCase):
    def setUp(self):
        super().setUp()
        import sc_ui  # sees the state files through screenctl's copies of the names
        for name in ("REQUEST_FILE", "ANSWER_FILE"):
            p = mock.patch.object(sc_ui.core, name, getattr(core, name))
            p.start()
            self.addCleanup(p.stop)

    def panel(self):
        import sc_ui
        p = sc_ui.Panel.__new__(sc_ui.Panel)  # no backend, no server: only the request logic
        with open(core.REQUEST_FILE, "w", encoding="utf-8") as f:
            json.dump({"id": "r-1", "created": time.time(), "timeout": 60}, f)
        return p

    def answered(self):
        with open(core.ANSWER_FILE, encoding="utf-8") as f:
            return json.load(f)["ok"]

    def test_request_hidden_until_the_guard_watches_it(self):
        p = self.panel()
        self.assertIsNone(p.visible_request())
        p.guard, p.guard_for = FakeGuard(), "r-1"
        self.assertEqual(p.visible_request()["id"], "r-1")

    def test_allow_with_clean_input_is_allowed(self):
        p = self.panel()
        p.guard, p.guard_for = FakeGuard(), "r-1"
        p.answer({"id": "r-1", "ok": True})
        self.assertTrue(self.answered())

    def test_allow_after_synthetic_input_is_refused(self):
        p = self.panel()
        p.guard, p.guard_for = FakeGuard(injected=True), "r-1"
        p.answer({"id": "r-1", "ok": True})
        self.assertFalse(self.answered())

    def test_guard_of_an_older_request_does_not_count(self):
        p = self.panel()
        p.guard, p.guard_for = FakeGuard(), "r-0"
        p.answer({"id": "r-1", "ok": True})
        self.assertFalse(self.answered())


@unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("AI_SCREEN_X11_GUARD_TEST")
                     and os.environ.get("DISPLAY") and shutil.which("xdotool"),
                     "needs Linux, an X server (Xvfb) and xdotool")
class RealX11(unittest.TestCase):
    def xdotool(self, *args):
        subprocess.run(["xdotool", *args], check=True)

    def test_quiet_screen_is_clean(self):
        with sc_guard.block_injected_input() as g:
            self.assertTrue(g.ok)
            time.sleep(0.3)
            self.assertFalse(g.injected())

    def test_xdotool_click_is_noticed(self):
        with sc_guard.block_injected_input() as g:
            self.assertTrue(g.ok)
            self.xdotool("click", "1")
            self.assertTrue(g.injected())

    def test_xdotool_key_is_noticed(self):
        with sc_guard.block_injected_input() as g:
            self.xdotool("key", "Return")
            self.assertTrue(g.injected())

    def test_synthetic_pointer_move_is_noticed(self):
        # xdotool mousemove warps the pointer (XWarpPointer, like SetCursorPos on Windows): no click,
        # no approval. A move sent through XTEST, the way screenctl moves the mouse, is noticed.
        import sc_x11
        with sc_guard.block_injected_input() as g:
            sc_x11.Backend().move(60, 60)
            self.assertTrue(g.injected())

    def test_real_window_click_through_xdotool_after_start_is_refused_in_dialog(self):
        import sc_confirm
        with mock.patch.object(sc_confirm, "_ask", side_effect=lambda *a: (self.xdotool("click", "1"), (True, "t"))[1]):
            self.assertFalse(sc_confirm.ask("t", "x")[0])

    def test_screenctl_own_backend_is_noticed(self):
        import sc_x11
        with sc_guard.block_injected_input() as g:
            be = sc_x11.Backend()
            be.move(30, 30)
            be.button("left")
            self.assertTrue(g.injected())


if __name__ == "__main__":
    unittest.main()
