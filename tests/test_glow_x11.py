"""The glow on a real X server (CI: Xvfb, with and without the xcompmgr compositor).

Runs only when AI_SCREEN_X11_GLOW_TEST is set to "composited" or "plain".
"""

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

MODE = os.environ.get("AI_SCREEN_X11_GLOW_TEST")


@unittest.skipUnless(sys.platform.startswith("linux") and MODE and os.environ.get("DISPLAY"),
                     "needs Linux, Xvfb and AI_SCREEN_X11_GLOW_TEST")
class RealX11Glow(unittest.TestCase):
    def surface(self):
        import sc_overlay
        import sc_x11
        return sc_overlay, sc_overlay.X11Surface(sc_x11.Backend())

    def test_glow_or_frame(self):
        sc_overlay, s = self.surface()
        g = s.glow()
        if MODE == "plain":
            self.assertIsNone(g)  # no compositor: the plain frame is drawn instead
            return
        self.assertIsNotNone(g)
        g.show(200, 150, 400, 300, sc_overlay.parse_color("#f97316"), 255)
        s.flush()
        time.sleep(1.0)
        from PIL import ImageGrab
        img = ImageGrab.grab().convert("RGB")
        r, gr, b = img.getpixel((201, 300))  # on the left edge
        self.assertGreater(r, b + 60)  # orange is there
        self.assertEqual(img.getpixel((400, 300)), img.getpixel((50, 50)))  # the middle is untouched
        g.dim()
        s.flush()
        g.hide()
        s.flush()


if __name__ == "__main__":
    unittest.main()
