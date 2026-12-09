"""The glow around the agent's window: colour from the settings, a see-through middle, the tag inside it."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import sc_core as core  # noqa: E402
import sc_overlay  # noqa: E402
from test_core import StateDirCase  # noqa: E402


def pixel(data, W, x, y):
    i = (y * W + x) * 4
    return tuple(data[i:i + 4])  # B, G, R, A (premultiplied)


class ColourTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(sc_overlay.parse_color("#f97316"), (249, 115, 22))
        self.assertEqual(sc_overlay.parse_color("F97316"), (249, 115, 22))

    def test_bad_value_falls_back_to_violet(self):
        self.assertEqual(sc_overlay.parse_color("orange"), sc_overlay.parse_color(sc_overlay.DEFAULT_COLOR))
        self.assertEqual(sc_overlay.parse_color(None), (139, 92, 246))

    def test_config_default_and_validation(self):
        from unittest import mock
        with mock.patch.object(core, "SETTINGS_FILE", os.path.join(HERE, "no-such-settings.json")):
            self.assertEqual(core.load_config()["overlay_color"].lower(), "#8b5cf6")


class GlowPictureTest(unittest.TestCase):
    def test_size_edge_and_clear_middle(self):
        data, W, H, top = sc_overlay.render_glow(300, 200, (249, 115, 22))
        g = sc_overlay.GLOW_OUT
        self.assertEqual((W, H, top), (300 + 2 * g, 200 + 2 * g, 0))
        self.assertEqual(len(data), W * H * 4)
        b, gr, r, a = pixel(data, W, g + 150, g)  # the top edge, mid-way
        self.assertGreater(a, 200)
        self.assertGreater(r, b)  # orange: red over blue
        self.assertEqual(pixel(data, W, W // 2, H // 2)[3], 0)  # the middle is see-through

    def test_fades_inward_smoothly(self):
        data, W, H, _ = sc_overlay.render_glow(400, 300, (139, 92, 246))
        g = sc_overlay.GLOW_OUT
        col = [pixel(data, W, g + 3 + k, H // 2)[3] for k in range(0, sc_overlay.GLOW_IN, 4)]
        self.assertEqual(col, sorted(col, reverse=True))  # never brighter further in
        self.assertLess(col[-1], 12)  # nearly nothing at the far end: no visible inner edge
        for a, b in zip(col, col[1:]):
            self.assertLess(a - b, 70)  # no cliff

    def test_premultiplied(self):
        data, W, H, _ = sc_overlay.render_glow(200, 150, (255, 255, 255))
        for i in range(0, len(data), 4 * 97):
            b, g, r, a = data[i:i + 4]
            self.assertLessEqual(max(b, g, r), a)

    def test_tag_above_or_inside(self):
        tag = sc_overlay.render_tag("ai-screen", "Ctrl+Alt+Q")
        data, W, H, top = sc_overlay.render_glow(400, 300, (139, 92, 246), tag)
        self.assertEqual(top, tag.size[1] + sc_overlay.TAG_GAP)
        self.assertEqual(pixel(data, W, sc_overlay.GLOW_OUT + 2, 2)[3], 255)  # the tag plate is opaque
        data, W, H, top = sc_overlay.render_glow(400, 300, (139, 92, 246), tag, tag_inside=True)
        self.assertEqual(top, 0)
        self.assertEqual(pixel(data, W, sc_overlay.GLOW_OUT + 2, sc_overlay.GLOW_OUT + 8)[3], 255)


class CaptureRoutingTest(unittest.TestCase):
    """A shot of a window on X11 must not hide the glow (it blinked) unless it has to."""

    class Ctx:
        sx, sy, sw, sh = 0, 0, 1920, 1080

        def __init__(self, be, target=None):
            self.be = be
            self.st = {"target": target or {"kind": "window", "id": 42}}

    class Backend:
        def __init__(self, clean):
            self.clean, self.plain = clean, 0

        def clean_grab(self, wid, rect):
            return self.clean

        def grab(self, bbox):
            from PIL import Image
            self.plain += 1
            return Image.new("RGB", (bbox[2] - bbox[0], bbox[3] - bbox[1]), (1, 2, 3))

    def run_grab(self, clean, target=None):
        import sc_images
        from unittest import mock
        be, hid = self.Backend(clean), []

        class Hidden:
            def __enter__(self):
                hid.append(1)

            def __exit__(self, *_):
                return False

        rect = {"x": 10, "y": 20, "w": 30, "h": 40}
        with mock.patch.object(sc_overlay, "is_running", return_value=True), \
                mock.patch.object(sc_images, "overlay_hidden", Hidden):
            img = sc_images.grab(self.Ctx(be, target), rect)
        return img, be, hid

    def test_clean_picture_is_used_without_hiding(self):
        from PIL import Image
        clean = Image.new("RGB", (30, 40), (9, 9, 9))
        img, be, hid = self.run_grab(clean)
        self.assertIs(img, clean)
        self.assertEqual((hid, be.plain), ([], 0))

    def test_falls_back_to_hiding_when_not_possible(self):
        img, be, hid = self.run_grab(None)
        self.assertEqual((hid, be.plain), ([1], 1))
        self.assertEqual(img.size, (30, 40))

    def test_previews_never_touch_the_overlay(self):
        import sc_images
        from unittest import mock
        be = self.Backend(None)
        with mock.patch.object(sc_images, "overlay_hidden", side_effect=AssertionError("hid the overlay")):
            img = sc_images.grab(self.Ctx(be), {"x": 10, "y": 20, "w": 30, "h": 40}, hide=False)
        self.assertEqual((be.plain, img.size), (1, (30, 40)))

    def test_screen_target_always_hides(self):
        img, be, hid = self.run_grab(object(), {"kind": "screen"})
        self.assertEqual((hid, be.plain), ([1], 1))


class SettingsTest(StateDirCase):
    def test_colour_saved_only_when_valid(self):
        import json
        import sc_ui
        from unittest import mock
        path = os.path.join(self.tmp, "settings.json")
        with mock.patch.object(sc_ui.core, "SETTINGS_FILE", path), mock.patch.object(core, "SETTINGS_FILE", path):
            p = sc_ui.Panel.__new__(sc_ui.Panel)
            p.save_settings({"overlay_color": "#F97316"})
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["overlay_color"], "#f97316")
            p.save_settings({"overlay_color": "red; rm -rf"})
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["overlay_color"], "#f97316")


if __name__ == "__main__":
    unittest.main()
