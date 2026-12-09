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

    def test_clean_grab_leaves_the_overlay_out(self):
        if MODE != "composited":
            self.skipTest("the window's own pixels need a compositor")
        sc_overlay, s = self.surface()
        X = s.X
        target = s.root.create_window(100, 100, 300, 200, 0, s.scr.root_depth, X.InputOutput, X.CopyFromParent,
                                      background_pixel=s.pixel((220, 20, 20)))
        target.map()
        bar = s.window(s.pixel((20, 20, 220)))  # an overlay window, tagged by the surface itself
        bar.configure(x=100, y=100, width=300, height=40)
        bar.map()
        s.flush()
        time.sleep(1.0)
        rect = {"x": 100, "y": 100, "w": 300, "h": 200}
        try:
            from PIL import ImageGrab
            self.assertEqual(ImageGrab.grab().convert("RGB").getpixel((150, 110)), (20, 20, 220))  # on the screen
            img = s.backend.clean_grab(target.id, rect)
            self.assertIsNotNone(img)
            self.assertEqual(img.getpixel((50, 10)), (220, 20, 20))  # but not in the window's own picture
            menu = s.root.create_window(150, 150, 100, 80, 0, s.scr.root_depth, X.InputOutput, X.CopyFromParent,
                                        background_pixel=s.pixel((20, 200, 20)), override_redirect=True)
            menu.map()
            s.flush()
            time.sleep(0.5)
            img = s.backend.clean_grab(target.id, rect)  # a menu above is painted on, the overlay still is not
            self.assertIsNotNone(img)
            self.assertEqual(img.getpixel((100, 100)), (20, 200, 20))  # the menu
            self.assertEqual(img.getpixel((50, 10)), (220, 20, 20))  # the window, no overlay
        finally:
            target.destroy()
            s.flush()


if __name__ == "__main__":
    unittest.main()
