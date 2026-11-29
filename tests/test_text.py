"""Unit tests for sc_text: see/find/wait/expect and acting by text, with a fake accessibility tree."""

import argparse
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import sc_text  # noqa: E402
from sc_common import Fail  # noqa: E402
from test_core import StateDirCase  # noqa: E402


def el(name, role="button", x=200, y=100, w=100, h=40, enabled=True, value=None):
    return {"name": name, "role": role, "x": x, "y": y, "w": w, "h": h, "enabled": enabled,
            "focused": False, "value": value, "password": False, "aid": ""}


class FakeTree:
    """Stands in for sc_uia_win: visible elements, plus some scrolled out of view."""

    def __init__(self, visible, hidden=()):
        self.visible, self.hidden = list(visible), list(hidden)

    def elements(self, hwnd, include_offscreen=False, **_):
        return self.visible + (self.hidden if include_offscreen else [])

    def focused(self):
        return next((e for e in self.visible if e.get("focused")), None)


class TextCase(StateDirCase):
    def tree(self, visible, hidden=()):
        t = FakeTree(visible, hidden)
        for p in (mock.patch.object(sc_text.sp, "backend", lambda: t),
                  mock.patch.object(sc_text, "_ocr_elements", lambda *a, **k: [])):
            p.start()
            self.addCleanup(p.stop)
        return t

    def run_quiet(self, plan):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            plan.run()
        return out.getvalue()


class LocateTest(TextCase):
    def test_exact_match_wins_over_prefix(self):
        self.tree([el("Войти через Google", y=300), el("Войти", y=400)])
        c = self.ctx()
        tgt = sc_text.core.resolve_target(c)
        self.assertEqual(sc_text.locate(c, tgt, "войти")["name"], "Войти")

    def test_ambiguous_match_lists_candidates(self):
        self.tree([el("OK", y=100), el("OK", y=500)])
        c = self.ctx()
        tgt = sc_text.core.resolve_target(c)
        with self.assertRaises(Fail) as cm:
            sc_text.locate(c, tgt, "OK")
        self.assertIn("--nth", str(cm.exception))
        self.assertEqual(sc_text.locate(c, tgt, "OK", nth=2)["y"], 500)

    def test_scrolled_away_element_gives_a_scroll_hint(self):
        self.tree([el("Шапка")], hidden=[el("Отправить", y=1900)])
        c = self.ctx()
        tgt = sc_text.core.resolve_target(c)
        with self.assertRaises(sc_text.NotMet) as cm:
            sc_text.locate(c, tgt, "Отправить")
        self.assertIn("below the visible area", str(cm.exception))

    def test_disabled_and_missing_are_not_met(self):
        self.tree([el("Далее", enabled=False)])
        c = self.ctx()
        tgt = sc_text.core.resolve_target(c)
        with self.assertRaises(sc_text.NotMet):
            sc_text.locate(c, tgt, "Далее")
        with self.assertRaises(sc_text.NotMet):
            sc_text.locate(c, tgt, "Нет такого")


class SeeTest(TextCase):
    def test_see_prints_shot_coordinates_without_a_screenshot(self):
        self.tree([el("Войти", x=100 + 500, y=50 + 250, w=100, h=50)])
        c = self.ctx(last_shot=None)
        args = argparse.Namespace(filter=None, role=None, limit=150, all=False, ocr=False, no_activate=True)
        out = self.run_quiet(sc_text.plan_see(c, args))
        # target at 100,50 2000x1000, scale 0.64: centre 550,275 in the window -> 352,176 shot px
        self.assertIn('1 button "Войти" 352,176', out)
        self.assertEqual(c.st["last_shot"]["w"], 1280)  # coordinates usable right away

    def test_filter_and_role(self):
        self.tree([el("Почта", role="link"), el("Почта", role="text"), el("Карты", role="link")])
        c = self.ctx()
        args = argparse.Namespace(filter="почт", role="link", limit=150, all=False, ocr=False, no_activate=True)
        out = self.run_quiet(sc_text.plan_see(c, args))
        self.assertIn("1 elements", out)


class WaitTest(TextCase):
    def args(self, **kw):
        base = dict(stable=False, text=None, gone=None, title=None, value=None, focused=None, role=None,
                    timeout=0, no_activate=True)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_text_present_is_met(self):
        self.tree([el("Готово")])
        out = self.run_quiet(sc_text.plan_expect(self.ctx(), self.args(text="готово")))
        self.assertIn("ok after", out)

    def test_not_met_reports_what_is_on_screen(self):
        self.tree([el("Ошибка входа", role="text"), el("Повторить")])
        with self.assertRaises(sc_text.NotMet) as cm:
            self.run_quiet(sc_text.plan_expect(self.ctx(), self.args(gone="Ошибка")))
        self.assertIn("Повторить", str(cm.exception))

    def test_value_check(self):
        self.tree([el("Email", role="edit", value="a@b.ru")])
        out = self.run_quiet(sc_text.plan_expect(self.ctx(), self.args(value=["email", "a@b.ru"])))
        self.assertIn("ok after", out)

    def test_needs_a_condition(self):
        self.tree([])
        with self.assertRaises(Fail):
            sc_text.plan_wait(self.ctx(), self.args())


class ByTextTest(TextCase):
    def test_click_by_text_finds_the_element_when_it_runs(self):
        tree = self.tree([])  # not there yet when the batch is planned
        got = {}

        def fake_click(c, args):
            got["xy"] = (args.x, args.y)
            return sc_text.Plan("click", lambda: None)

        c = self.ctx()
        args = argparse.Namespace(cmd="click", text_q="Сохранить", role=None, nth=None, x=None, y=None)
        plan = sc_text.by_text(fake_click, "Click", "Кликнуть по")(c, args)
        tree.visible.append(el("Сохранить", x=100 + 1000, y=50 + 500, w=200, h=100))
        self.run_quiet(plan)
        self.assertEqual(tuple(round(v) for v in got["xy"]), (704, 352))  # centre 1100,550 in window * 0.64


class BatchTextTest(unittest.TestCase):
    def test_batch_accepts_text_steps_and_checks_xy(self):
        import screenctl
        parser = screenctl.build_parser()
        steps = screenctl.parse_batch("click --text 'Войти'\nexpect --text 'Профиль'\ntype --into Email a@b.ru\n",
                                      parser)
        self.assertEqual([s.cmd for s in steps], ["click", "expect", "type"])
        with self.assertRaises(Fail):
            screenctl.parse_batch("click 10\n", parser)


if __name__ == "__main__":
    unittest.main()
