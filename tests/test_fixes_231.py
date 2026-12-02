"""2.3.1: a stop that says when and how it was set, paging long lists, whole link addresses, masked
fields that drop typed characters, and "scroll there" hints that point at a hidden copy."""

import argparse
import contextlib
import io
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import sc_core as core  # noqa: E402
import sc_perceive as sp  # noqa: E402
import sc_text  # noqa: E402
import sc_web  # noqa: E402
from sc_common import Denied  # noqa: E402
from test_core import StateDirCase  # noqa: E402
from test_text import TextCase, el  # noqa: E402


class PauseTest(StateDirCase):
    def test_reason_names_the_button_and_the_time(self):
        since = time.time() - 3 * 3600
        with open(core.PAUSE_FILE, "w") as f:
            f.write(f"{since} panel\n")
        info = core.pause_info()
        self.assertEqual(info["who"], "panel")
        reason = core.pause_reason(info)
        self.assertIn("Emergency stop", reason)
        self.assertIn(time.strftime("%d.%m", time.localtime(since)), reason)
        self.assertIn("3 h", reason)

    def test_paused_error_tells_how_and_when(self):
        core.set_paused(True, "hotkey")
        with self.assertRaises(Denied) as e:
            core.check_paused()
        self.assertIn("stop hotkey", str(e.exception))
        self.assertIn("ago", str(e.exception))

    def test_stop_stays_without_expiry(self):
        with open(core.PAUSE_FILE, "w") as f:
            f.write(f"{time.time() - 30 * 86400} panel\n")
        self.assertTrue(core.is_paused())

    def test_stop_lifts_itself_after_the_chosen_hours(self):
        with open(core.PAUSE_FILE, "w") as f:
            f.write(f"{time.time() - 13 * 3600} panel\n")
        cfg = dict(core.load_config(), pause_expire_hours=12)
        with mock.patch.object(core, "load_config", lambda: cfg):
            self.assertFalse(core.is_paused())
        self.assertFalse(os.path.exists(core.PAUSE_FILE))

    def test_recent_stop_does_not_expire(self):
        core.set_paused(True, "panel")
        cfg = dict(core.load_config(), pause_expire_hours=12)
        with mock.patch.object(core, "load_config", lambda: cfg):
            self.assertTrue(core.is_paused())

    def test_old_format_without_time_still_stops(self):
        with open(core.PAUSE_FILE, "w") as f:
            f.write("")
        self.assertTrue(core.is_paused())
        self.assertEqual(core.pause_reason(core.pause_info()), "(?)")


class PagingTest(unittest.TestCase):
    def test_first_page_says_how_to_go_on(self):
        shown, footer = sp.page_of(list(range(400)), 0, 150)
        self.assertEqual(len(shown), 150)
        self.assertIn("1-150 of 400", footer)
        self.assertIn("--offset 150", footer)

    def test_next_page_and_the_end(self):
        shown, footer = sp.page_of(list(range(400)), 300, 150)
        self.assertEqual(shown[0], 300)
        self.assertIn("the end", footer)

    def test_short_list_has_no_footer(self):
        self.assertEqual(sp.page_of([1, 2], 0, 150), ([1, 2], None))

    def test_offset_past_the_end(self):
        shown, footer = sp.page_of([1, 2], 10, 150)
        self.assertEqual(shown, [])
        self.assertIn("past the end", footer)


LONG = "https://www.dns-shop.ru/product/cdff4904c1e7ed20/videokarta-msi-geforce-rtx-5070-ventus-2x-oc/"


class FullTextTest(TextCase):
    def test_link_address_is_cut_by_default_and_whole_with_full(self):
        link = el("RTX 5070", role="link", value=LONG)
        cut = sp.format_line(1, link, lambda p: p)
        self.assertNotIn(LONG, cut)
        self.assertIn(LONG, sp.format_line(1, link, lambda p: p, full=True))

    def test_see_pages_and_full(self):
        self.tree([el(f"item {i}", role="link", y=60 + i, value=LONG + str(i)) for i in range(30)])
        c = self.ctx()
        args = argparse.Namespace(filter=None, role=None, limit=10, offset=10, all=False, ocr=False,
                                  no_activate=True, full=True)
        out = self.run_quiet(sc_text.plan_see(c, args))
        self.assertIn("11 link", out)
        self.assertIn(LONG + "10", out)
        self.assertIn("--offset 20", out)

    def test_page_shows_link_addresses(self):
        doc = el("Магазин", role="document", x=100, y=150, w=2000, h=900, value="https://shop.example/")
        self.tree([doc, el("RTX 5070", role="link", y=300, value=LONG)])
        out = self.run_quiet(sc_web.plan_page(self.ctx(), argparse.Namespace(grep=None, limit=400,
                                                                             no_activate=True)))
        self.assertIn("RTX 5070 → " + LONG, out)


class SticksTest(unittest.TestCase):
    def test_mask_formatting_still_counts(self):
        self.assertTrue(sc_text.sticks("15000", "15 000 ₽"))
        self.assertTrue(sc_text.sticks("15000", "от 15 000"))

    def test_eaten_characters_do_not(self):
        self.assertFalse(sc_text.sticks("15000", "5"))
        self.assertFalse(sc_text.sticks("15000", "50"))


class ScrollHintTest(TextCase):
    def find(self, c, q):
        tgt = core.resolve_target(c)
        with self.assertRaises(sc_text.NotMet) as e:
            sc_text.locate(c, tgt, q)
        return str(e.exception)

    def test_nearest_copy_wins_over_a_hidden_one_far_above(self):
        self.tree([el("Каталог", role="text", y=200)],
                  hidden=[el("Объявление", y=-3000), el("Объявление", y=1300)])
        self.assertIn("below", self.find(self.ctx(), "Объявление"))

    def test_same_hint_after_a_scroll_says_it_is_hidden(self):
        self.tree([el("Каталог", role="text", y=200)], hidden=[el("Объявление", y=-310)])
        c = self.ctx()
        first = self.find(c, "Объявление")
        self.assertIn("above", first)
        self.assertNotIn("hidden", first)
        c.st["scrolled_at"] = time.time() + 1
        again = self.find(c, "Объявление")
        self.assertIn("does not move with the page", again)

    def test_same_hint_without_a_scroll_is_plain_advice(self):
        self.tree([el("Каталог", role="text", y=200)], hidden=[el("Объявление", y=1400)])
        c = self.ctx()
        self.find(c, "Объявление")
        self.assertNotIn("does not move", self.find(c, "Объявление"))


class TypeIntoMaskTest(TextCase):
    def test_eaten_digits_are_pasted_instead(self):
        field = el("Цена от", role="edit", y=300, value="")
        field["focused"] = True
        self.tree([field])
        c = self.ctx()
        pasted = []

        def typed(*_a, **_k):
            field["value"] = "5"  # the mask kept one character

        def paste(text):
            pasted.append(text)
            field["value"] = "15 000"

        c.be.paste_text = paste
        c.be.press_combo = lambda *a, **k: None
        type_plan = lambda c, a: core.Plan("type", lambda: typed(), label="type")
        click_plan = lambda c, a: core.Plan("click", lambda: None, label="click")
        plan = sc_text.plan_type_into(type_plan, click_plan)
        args = argparse.Namespace(cmd="type", text="15000", text_value="15000", into="Цена от", clear=False,
                                  enter=False, paste=False, no_activate=True, role=None, nth=None)
        with mock.patch.object(core, "ensure_focus", lambda c: None),                 mock.patch.object(sc_text, "focused_in", lambda c, t: field):
            out = self.run_quiet(plan(c, args))
        self.assertEqual(pasted, ["15000"])
        self.assertIn("pasting it instead", out)
        self.assertIn("15 000", out)


if __name__ == "__main__":
    unittest.main()
