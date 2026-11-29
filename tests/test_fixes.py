"""Tests for the review fixes: deny lists, glide limits, focus on non-window targets, wait --stable, --clear."""

import argparse
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import sc_core as core  # noqa: E402
import sc_text  # noqa: E402
from sc_common import Fail  # noqa: E402
from test_core import OTHER, StateDirCase  # noqa: E402


class DenyListTest(unittest.TestCase):
    def test_alt_esc_is_refused(self):
        with self.assertRaises(Fail):
            core.check_combo_allowed(core.split_combo("alt+Escape"))
        core.check_combo_allowed(core.split_combo("Escape"))  # plain Escape (close a popup) stays allowed


class GlideTest(StateDirCase):
    def test_explicit_duration_is_capped(self):
        c = self.ctx()
        with self.assertRaises(Fail):
            core.glide(c, 600, 600, duration=30)

    def test_cli_rejects_long_duration(self):
        import screenctl
        parser = screenctl.build_parser()
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            parser.parse_args(["click", "1", "2", "--duration", "60"])
        self.assertEqual(parser.parse_args(["click", "1", "2", "--duration", "1.5"]).duration, 1.5)

    def test_batch_has_a_step_limit(self):
        import screenctl
        with self.assertRaises(Fail):
            screenctl.parse_batch("key Tab\n" * (screenctl.MAX_BATCH_STEPS + 1), screenctl.build_parser())


class ForegroundTest(StateDirCase):
    def test_monitor_target_needs_the_front_window_inside_it(self):
        c = self.ctx()
        inside = {"kind": "region", "x": 0, "y": 0, "w": 2560, "h": 1440}
        outside = {"kind": "region", "x": 2300, "y": 1200, "w": 200, "h": 200}
        self.assertTrue(core.foreground_ok(c, inside))   # fake front window: 100,50 2000x1000, centre inside
        self.assertFalse(core.foreground_ok(c, outside))

    def test_window_target_rejects_another_front_window(self):
        c = self.ctx()
        c.be.fg = OTHER
        self.assertFalse(core.foreground_ok(c, core.resolve_target(c)))


class StableTest(StateDirCase):
    def args(self, **kw):
        base = dict(stable=True, text=None, gone=None, title=None, value=None, focused=None, role=None,
                    timeout=1, no_activate=True)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_not_settled_is_not_met(self):
        import sc_images
        with mock.patch.object(sc_images, "wait_stable", lambda *a: (1000, False)):
            with self.assertRaises(sc_text.NotMet):
                sc_text.plan_expect(self.ctx(), self.args()).run()

    def test_settled_is_ok(self):
        import io
        import contextlib
        import sc_images
        with mock.patch.object(sc_images, "wait_stable", lambda *a: (300, True)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                sc_text.plan_expect(self.ctx(), self.args()).run()
        self.assertIn("settled after 300", out.getvalue())


class ClearTest(StateDirCase):
    def test_clear_without_into_fails(self):
        import sc_actions
        args = argparse.Namespace(cmd="type", text="x", text_value="x", into=None, clear=True, enter=False,
                                  newline="enter", delay=None, shot=False, wait=0, grid=False)
        with self.assertRaises(Fail):
            sc_actions.PLANNERS["type"](self.ctx(), args)


class FocusedInTest(StateDirCase):
    def test_focus_in_another_program_is_hidden(self):
        c = self.ctx()
        tgt = core.resolve_target(c)
        other = {"name": "Пароль", "role": "edit", "pid": 222, "x": 0, "y": 0, "w": 10, "h": 10}
        mine = dict(other, pid=111)
        for f, expect in ((other, None), (mine, mine)):
            fake = mock.Mock(focused=lambda f=f: f)
            with mock.patch.object(sc_text.sp, "backend", lambda fake=fake: fake):
                self.assertEqual(sc_text.focused_in(c, tgt), expect)


if __name__ == "__main__":
    unittest.main()
