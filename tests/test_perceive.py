"""Unit tests for sc_perceive (pure logic) and smoke tests for the platform modules.

Run: python -m unittest discover -s tests   (or pytest tests)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import sc_perceive as P  # noqa: E402


def el(name, role="button", x=0, y=0, w=100, h=20, enabled=True, value=None, aid="", focused=False,
       password=False):
    return {"name": name, "role": role, "x": x, "y": y, "w": w, "h": h, "enabled": enabled, "focused": focused,
            "value": value, "password": password, "aid": aid}


class NormTest(unittest.TestCase):
    def test_casefold_yo_and_whitespace(self):
        self.assertEqual(P.norm("  Всё  ЕЩЁ\n готово "), "все еще готово")

    def test_none_is_empty(self):
        self.assertEqual(P.norm(None), "")


class MatchTest(unittest.TestCase):
    def test_tiers_exact_prefix_word_contains(self):
        els = [el("Войти через Google", y=40), el("Перевойти", y=30), el("Войти", y=50), el("Можно войти", y=10)]
        names = [e["name"] for e in P.match(els, "войти")]
        self.assertEqual(names, ["Войти", "Войти через Google", "Можно войти", "Перевойти"])

    def test_yo_insensitive(self):
        self.assertEqual(len(P.match([el("Ещё")], "еще")), 1)

    def test_interactive_beats_text_same_tier(self):
        els = [el("Купить", role="text", y=0), el("Купить", role="button", y=100)]
        self.assertEqual(P.match(els, "купить")[0]["role"], "button")

    def test_disabled_after_enabled(self):
        els = [el("OK", enabled=False, y=0), el("OK", y=100)]
        self.assertTrue(P.match(els, "ok")[0]["enabled"])

    def test_disabled_exact_still_beats_enabled_prefix(self):
        els = [el("Send later", y=0), el("Send", enabled=False, y=50)]
        self.assertEqual(P.match(els, "send")[0]["name"], "Send")

    def test_value_and_aid_rank_below_name(self):
        els = [el("Поиск", role="edit", y=100), el("", role="edit", value="поиск", y=0),
               el("", role="button", aid="поиск", y=50)]
        out = P.match(els, "поиск")
        self.assertEqual(out[0]["name"], "Поиск")
        self.assertEqual(len(out), 3)
        self.assertGreater(out[1]["score"], out[2]["score"])

    def test_role_filter_and_aliases(self):
        els = [el("Email", role="text"), el("Email", role="edit", y=30)]
        self.assertEqual([e["role"] for e in P.match(els, "email", role="edit")], ["edit"])
        self.assertEqual([e["role"] for e in P.match(els, "email", role="textbox")], ["edit"])
        self.assertEqual(P.match([el("x", role="radiobutton")], "x", role="button"), [])
        self.assertEqual(len(P.match([el("x", role="splitbutton")], "x", role="button")), 1)

    def test_nth_among_equally_best_in_reading_order(self):
        els = [el("Ответить", y=300), el("Ответить", y=100), el("Ответить всем", y=0)]
        self.assertEqual(P.match(els, "ответить", nth=1)[0]["y"], 100)
        self.assertEqual(P.match(els, "ответить", nth=2)[0]["y"], 300)
        self.assertEqual(P.match(els, "ответить", nth=3)[0]["name"], "Ответить всем")
        self.assertEqual(P.match(els, "ответить", nth=4), [])
        self.assertEqual(P.match(els, "ответить", nth=0), [])

    def test_no_match_and_empty_query(self):
        self.assertEqual(P.match([el("abc")], "xyz"), [])
        self.assertEqual(P.match([el("abc")], ""), [])

    def test_does_not_mutate_input(self):
        els = [el("Войти")]
        P.match(els, "войти")
        self.assertNotIn("score", els[0])

    def test_regex_chars_in_query_are_literal(self):
        self.assertEqual(len(P.match([el("C++ (beta)")], "c++ (beta)")), 1)


class FormatTest(unittest.TestCase):
    @staticmethod
    def half(p):
        return p[0] / 2, p[1] / 2

    def test_basic_line(self):
        line = P.format_line(12, el("Войти", x=1200, y=800, w=240, h=64), self.half)
        self.assertEqual(line, '12 button "Войти" 660,416 120x32')

    def test_flags_and_value(self):
        line = P.format_line(3, el("Email", role="edit", value="a@b.c", enabled=False, focused=True), self.half)
        self.assertIn("[disabled]", line)
        self.assertIn("[focused]", line)
        self.assertTrue(line.endswith('="a@b.c"'))

    def test_password_never_shows_value(self):
        line = P.format_line(1, el("Пароль", role="edit", value="secret", password=True), self.half)
        self.assertIn("[password]", line)
        self.assertNotIn("secret", line)

    def test_unnamed_uses_aid_and_quotes_escaped(self):
        self.assertIn("#closeBtn", P.format_line(1, el("", aid="closeBtn"), self.half))
        self.assertIn('"say \\"hi\\""', P.format_line(1, el('say "hi"'), self.half))

    def test_long_name_truncated(self):
        line = P.format_line(1, el("x" * 300), self.half)
        self.assertLess(len(line), 140)
        self.assertIn("…", line)


class OffscreenTest(unittest.TestCase):
    rect = {"x": 0, "y": 0, "w": 1000, "h": 800}

    def test_visible(self):
        self.assertTrue(P.visible_in(el("a", x=10, y=10), self.rect))
        self.assertIsNone(P.offscreen_hint(el("a", x=10, y=10), self.rect))

    def test_below_and_above(self):
        self.assertEqual(P.offscreen_hint(el("a", y=1430, h=20), self.rect), "below the visible area by ~640 px")
        self.assertEqual(P.offscreen_hint(el("a", y=-310, h=20), self.rect), "above the visible area by ~300 px")

    def test_right(self):
        self.assertTrue(P.offscreen_hint(el("a", x=1500, y=10), self.rect).startswith("right of"))


class OcrElementsTest(unittest.TestCase):
    def test_converts_image_px_to_root_px(self):
        lines = [{"text": " Hello   world ", "x": 50, "y": 20, "w": 100, "h": 10, "kind": "line"},
                 {"text": "  ", "x": 0, "y": 0, "w": 1, "h": 1, "kind": "word"}]
        out = P.ocr_elements(lines, origin_x=-1920, origin_y=100, scale=0.5)
        self.assertEqual(len(out), 1)
        e = out[0]
        self.assertEqual((e["name"], e["role"], e["x"], e["y"], e["w"], e["h"]),
                         ("Hello world", "text(ocr)", -1820, 140, 200, 20))
        self.assertEqual(e["kind"], "line")
        self.assertEqual(len(P.match(out, "hello")), 1)


class DiffTest(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.Image = Image
        self.a = Image.new("RGB", (100, 50), (255, 255, 255))

    def test_identical(self):
        self.assertEqual(P.diff_ratio(self.a, self.a.copy()), 0.0)
        self.assertIsNone(P.changed_bbox(self.a, self.a.copy()))

    def test_small_noise_ignored(self):
        b = self.Image.new("RGB", (100, 50), (245, 250, 240))
        self.assertEqual(P.diff_ratio(self.a, b), 0.0)

    def test_changed_area(self):
        b = self.a.copy()
        b.paste((0, 0, 0), (10, 20, 30, 30))  # 20 x 10 block
        self.assertAlmostEqual(P.diff_ratio(self.a, b), 200 / 5000)
        self.assertEqual(P.changed_bbox(self.a, b), (10, 20, 20, 10))

    def test_size_mismatch_raises(self):
        with self.assertRaises(ValueError):
            P.diff_ratio(self.a, self.Image.new("RGB", (10, 10)))


@unittest.skipUnless(sys.platform == "win32", "Windows UI Automation")
class UiaSmokeTest(unittest.TestCase):
    def test_elements_of_foreground_window(self):
        import ctypes
        import sc_uia_win
        self.assertTrue(sc_uia_win.available())
        hwnd = ctypes.WinDLL("user32").GetForegroundWindow()
        if not hwnd:
            self.skipTest("no foreground window")
        els = sc_uia_win.elements(hwnd, timeout_s=1.0)
        self.assertIsInstance(els, list)
        for e in els[:50]:
            self.assertTrue({"name", "role", "x", "y", "w", "h", "enabled", "focused", "value", "password",
                             "aid"} <= set(e))
            self.assertGreater(e["w"], 0)
            if e["password"]:
                self.assertIsNone(e["value"])

    def test_element_at_and_focused_do_not_crash(self):
        import sc_uia_win
        hit = sc_uia_win.element_at(5, 5)
        if hit is not None:
            self.assertIn("pid", hit)
            self.assertIn("hwnd", hit)
        f = sc_uia_win.focused()
        self.assertTrue(f is None or "role" in f)

    def test_bad_hwnd_raises(self):
        import sc_uia_win
        with self.assertRaises(OSError):
            sc_uia_win.elements(0x7FFFFFF0)

    def test_backend_picks_uia(self):
        self.assertEqual(P.backend().__name__, "sc_uia_win")


class OcrParseTest(unittest.TestCase):
    def test_tesseract_tsv(self):
        import sc_ocr
        tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
               "5\t1\t1\t1\t1\t1\t10\t20\t30\t10\t95\tПривет\n"
               "5\t1\t1\t1\t1\t2\t45\t21\t40\t10\t95\tмир\n"
               "5\t1\t1\t1\t2\t1\t10\t40\t20\t10\t95\tok\n")
        flat = sc_ocr._flatten(sc_ocr._parse_tsv(tsv), 1.0)
        lines = [f for f in flat if f["kind"] == "line"]
        self.assertEqual([ln["text"] for ln in lines], ["Привет мир", "ok"])
        self.assertEqual((lines[0]["x"], lines[0]["y"], lines[0]["w"], lines[0]["h"]), (10, 20, 75, 11))

    def test_flatten_rescales(self):
        import sc_ocr
        flat = sc_ocr._flatten([{"text": "a", "words": [{"text": "a", "x": 5, "y": 5, "w": 10, "h": 10}]}], 0.5)
        self.assertEqual((flat[0]["x"], flat[0]["w"]), (10, 20))


if __name__ == "__main__":
    unittest.main()
