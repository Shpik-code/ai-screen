"""Unit tests for sc_web: url/page/goto/reveal with a fake accessibility tree."""

import argparse
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import sc_web  # noqa: E402
from sc_common import Fail  # noqa: E402
from test_text import TextCase, el  # noqa: E402

# target window: 100,50 2000x1000; the page (document) starts below a 100 px toolbar
DOC = el("Магазин", role="document", x=100, y=150, w=2000, h=900, value="https://shop.example/cart")
BAR = el("Адресная строка и строка поиска", role="edit", x=300, y=80, w=900, h=30, value="shop.example/cart")


class UrlTest(unittest.TestCase):
    def test_document_value_is_the_url(self):
        self.assertEqual(sc_web.current_url([BAR, DOC]), "https://shop.example/cart")

    def test_address_bar_by_name_or_by_value(self):
        self.assertIs(sc_web.address_bar([DOC, BAR]), BAR)
        nameless = dict(BAR, name="")
        self.assertIs(sc_web.address_bar([DOC, nameless]), nameless)

    def test_normalize_url(self):
        self.assertEqual(sc_web.normalize_url("ya.ru/search"), "https://ya.ru/search")
        self.assertEqual(sc_web.normalize_url("http://x.ru"), "http://x.ru")
        self.assertEqual(sc_web.normalize_url("127.0.0.1:8765/a.html"), "http://127.0.0.1:8765/a.html")
        self.assertEqual(sc_web.normalize_url("localhost:3000"), "http://localhost:3000")
        for bad in ("javascript:alert(1)", "file:///C:/secret.txt", "chrome://settings", "a b.ru"):
            with self.assertRaises(Fail):
                sc_web.normalize_url(bad)


class AddressCheckTest(unittest.TestCase):
    """goto opens a page only when the address bar holds what was typed (2026-12-02: a stray 404)."""

    def test_same_address_in_the_forms_browsers_show(self):
        same = sc_web._same_address
        self.assertTrue(same("127.0.0.1:18765/chat2.html", "http://127.0.0.1:18765/chat2.html"))
        self.assertTrue(same("ru.wikipedia.org/wiki/Кот", "https://ru.wikipedia.org/wiki/%D0%9A%D0%BE%D1%82"))
        self.assertFalse(same("http://127.0.0.1:18765/chat2.ht", "http://127.0.0.1:18765/chat2.html"))
        self.assertFalse(same("", "https://example.com"))


class PageTest(TextCase):
    def test_page_lists_offscreen_text_and_skips_toolbar(self):
        self.tree([BAR, el("Назад", x=110, y=80, w=30, h=30), DOC, el("Корзина", role="text", y=200)],
                  hidden=[el("Оформить заказ", y=2500)])
        c = self.ctx()
        out = self.run_quiet(sc_web.plan_page(c, argparse.Namespace(grep=None, limit=400, no_activate=True)))
        self.assertIn("https://shop.example/cart", out)
        self.assertIn("text [", out)
        self.assertIn("↓ ~", out)
        self.assertIn("Оформить заказ", out)
        self.assertNotIn("Назад", out)  # browser toolbar, not the page

    def test_grep(self):
        self.tree([DOC, el("Корзина", role="text", y=200), el("Каталог", role="link", y=300)])
        out = self.run_quiet(sc_web.plan_page(self.ctx(), argparse.Namespace(grep="катал", limit=400,
                                                                             no_activate=True)))
        self.assertIn("Каталог", out)
        self.assertNotIn("Корзина", out)


class RevealTest(TextCase):
    def test_reveal_scrolls_until_the_element_is_in_the_middle(self):
        target = el("Итого", role="text", y=2400)
        tree = self.tree([DOC], hidden=[target])
        c = self.ctx()
        wheel_calls = []

        def wheel(direction, ticks, delay=0, check=None):
            wheel_calls.append((direction, ticks))
            target["y"] -= ticks * sc_web.WHEEL_PX * (1 if direction == "down" else -1)
            if sc_web.sp.visible_in(target, DOC):
                if target in tree.hidden:
                    tree.hidden.remove(target)
                    tree.visible.append(target)

        c.be.wheel = wheel
        with mock.patch.object(sc_web.core, "glide", lambda *a, **k: None), \
                mock.patch.object(sc_web.time, "sleep", lambda *_: None):
            got = sc_web.reveal_to(c, sc_web.core.resolve_target(c), "Итого")
        self.assertTrue(sc_web.sp.visible_in(got, DOC))
        self.assertTrue(all(d == "down" for d, _ in wheel_calls))

    def test_element_at_the_page_end_is_accepted_when_scrolling_stops(self):
        last = el("Конец", role="text", y=1000)  # visible, low on the page; the page cannot scroll further
        self.tree([DOC, last])
        c = self.ctx()
        calls = []
        c.be.wheel = lambda *a, **k: calls.append(a)  # wheel does nothing: we are at the bottom
        with mock.patch.object(sc_web.core, "glide", lambda *a, **k: None), \
                mock.patch.object(sc_web.time, "sleep", lambda *_: None):
            got = sc_web.reveal_to(c, sc_web.core.resolve_target(c), "Конец")
        self.assertEqual(got["name"], "Конец")
        self.assertEqual(len(calls), 1)  # one try, then it saw nothing move

    def test_missing_element_is_not_met(self):
        self.tree([DOC])
        with self.assertRaises(sc_web.st.NotMet):
            sc_web.reveal_to(self.ctx(), sc_web.core.resolve_target(self.ctx()), "Нет такого")


class OwnWindowTest(unittest.TestCase):
    def test_a_browser_page_titled_like_the_app_is_not_ours(self):
        core = sc_web.core
        with mock.patch.object(core, "own_pids", lambda: {1}):
            self.assertFalse(core._is_own(None, {"pid": 5, "title": "ai-screen test — Edge", "class": "msedge.exe"}))
            self.assertFalse(core._is_own(None, {"pid": 5, "title": "ai-screen", "class": "msedge.exe"}))
            self.assertTrue(core._is_own(None, {"pid": 5, "title": "ai-screen", "class": "pythonw.exe"}))
            self.assertTrue(core._is_own(None, {"pid": 1, "title": "anything", "class": "x.exe"}))


class StdinTest(unittest.TestCase):
    def test_utf8_cyrillic_and_utf16_survive(self):
        import screenctl
        text = "click --text 'Назад'\n"
        self.assertEqual(screenctl.decode_input(text.encode("utf-8")), text)
        self.assertEqual(screenctl.decode_input(b"\xef\xbb\xbf" + text.encode("utf-8")), text)
        self.assertEqual(screenctl.decode_input(text.encode("utf-16")), text)

    def test_batch_through_a_real_pipe_keeps_cyrillic(self):
        import subprocess
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "screenctl.py")
        code = ("import sys; sys.path.insert(0, r'%s'); import screenctl; "
                "print(screenctl.read_stdin().strip() == \"click --text 'Назад'\")" % os.path.dirname(script))
        p = subprocess.run([sys.executable, "-c", code], input="click --text 'Назад'\n".encode("utf-8"),
                           capture_output=True, timeout=60)
        self.assertEqual(p.stdout.strip(), b"True")


class CliTest(unittest.TestCase):
    def test_batch_accepts_web_steps(self):
        import screenctl
        p = screenctl.build_parser()
        steps = screenctl.parse_batch("goto ya.ru\nreveal --text 'Итого'\nmark --text 'Итого'\n", p)
        self.assertEqual([s.cmd for s in steps], ["goto", "reveal", "mark"])
        with self.assertRaises(Fail):
            screenctl.parse_batch("mark 1 2\n", p)


if __name__ == "__main__":
    unittest.main()
