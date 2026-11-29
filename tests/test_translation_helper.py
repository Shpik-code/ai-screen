"""Every module that imports the translation helper T must still have it callable after import
(a module-level `T = 3` once shadowed it in sc_overlay and the frame crashed on every start)."""

import importlib
import os
import re
import sys
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)

import sc_i18n  # noqa: E402

SKIP = {"sc_win", "sc_uia_win", "sc_guard", "sc_overlay_tk"} if sys.platform != "win32" else set()
SKIP |= {"sc_x11", "sc_atspi"} if sys.platform == "win32" else set()


class HelperNotShadowedTest(unittest.TestCase):
    def test_T_is_the_helper_everywhere(self):
        checked = 0
        for name in sorted(os.listdir(SCRIPTS)):
            if not name.endswith(".py") or name[:-3] in SKIP:
                continue
            src = open(os.path.join(SCRIPTS, name), encoding="utf-8").read()
            if not re.search(r"^from sc_i18n import .*\bT\b", src, re.M):
                continue
            mod = importlib.import_module(name[:-3])
            self.assertIs(getattr(mod, "T", None), sc_i18n.T, f"{name}: T is shadowed")
            checked += 1
        self.assertGreater(checked, 3)


if __name__ == "__main__":
    unittest.main()
