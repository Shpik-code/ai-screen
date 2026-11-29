"""Language of what the person reads: English by default, Russian by setting or a Russian OS."""

import io
import json
import os
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import sc_i18n  # noqa: E402

CYRILLIC = re.compile("[Ѐ-ӿ]")


class LanguageTest(unittest.TestCase):
    def tearDown(self):
        sc_i18n.configure("en")

    def test_explicit_setting_wins(self):
        sc_i18n.configure("ru")
        self.assertEqual(sc_i18n.T("Allow", "Разрешить"), "Разрешить")
        sc_i18n.configure("en")
        self.assertEqual(sc_i18n.T("Allow", "Разрешить"), "Allow")

    def test_unknown_setting_means_auto(self):
        with mock.patch.object(sc_i18n, "detect_os_language", return_value="ru"):
            self.assertEqual(sc_i18n.resolve("klingon"), "ru")
            self.assertEqual(sc_i18n.resolve("auto"), "ru")

    @unittest.skipIf(sys.platform == "win32", "environment variables decide only off Windows")
    def test_linux_locale(self):
        env = {"LANG": "ru_RU.UTF-8"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(sc_i18n.detect_os_language(), "ru")
        with mock.patch.dict(os.environ, {"LANG": "de_DE.UTF-8"}, clear=True):
            self.assertEqual(sc_i18n.detect_os_language(), "en")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(sc_i18n.detect_os_language(), "en")

    def test_detection_returns_a_known_language(self):
        self.assertIn(sc_i18n.detect_os_language(), sc_i18n.LANGUAGES)

    def test_config_validates_language(self):
        import sc_core
        with mock.patch.object(sc_core, "CONFIG_FILE", os.path.join(ROOT, "no-such-config.json")):
            cfg = sc_core.load_config()
        self.assertEqual(cfg["language"], "auto")


class TranslatedStringsTest(unittest.TestCase):
    def test_target_names_follow_the_language(self):
        import sc_core
        tgt = {"kind": "screen", "w": 100, "h": 50}
        sc_i18n.configure("en")
        self.assertTrue(sc_core.target_name(tgt).startswith("the whole screen"))
        sc_i18n.configure("ru")
        self.assertTrue(sc_core.target_name(tgt).startswith("весь экран"))
        sc_i18n.configure("en")


class AppPageTest(unittest.TestCase):
    def setUp(self):
        ui = os.path.join(ROOT, "scripts", "ui")
        self.html = io.open(os.path.join(ui, "index.html"), encoding="utf-8").read()
        js = io.open(os.path.join(ui, "i18n.js"), encoding="utf-8").read()
        self.ru = json.loads(js[js.index("{"):js.rindex("}") + 1])

    def test_page_is_english_and_russian_lives_in_the_dictionary(self):
        lines = [ln for ln in self.html.splitlines() if CYRILLIC.search(ln)]
        self.assertEqual(len(lines), 1, lines)  # only the "Русский" label of the language switch
        self.assertIn("Русский", lines[0])
        self.assertIn('<script src="/i18n.js">', self.html)
        self.assertGreater(len(self.ru), 80)
        self.assertTrue(all(CYRILLIC.search(v) or v == k for k, v in self.ru.items()))

    def test_every_L_string_in_the_page_has_a_russian_entry(self):
        keys = set(re.findall(r'(?<![\w.])L\("((?:[^"\\]|\\.)*)"', self.html))
        missing = sorted(k for k in keys if k.replace('\\"', '"') not in self.ru)
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
