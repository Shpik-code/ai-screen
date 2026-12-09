"""Everything screenctl does with pixels: capture, shots, zoom grids, previews, change detection."""

import json
import os
import sys
import time

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFont
except ImportError:
    sys.exit("screenctl: Pillow is missing. Install: python -m pip install --user pillow "
             "(Debian/Ubuntu: sudo apt install python3-pil)")

import sc_core as core
from sc_common import Fail

THUMB_FILE = os.path.join(core.STATE_DIR, "prev-thumb.png")
THUMB_K = 4                # change detection works on 1/4-size thumbnails
CHANGE_THRESHOLD = 24      # per-channel difference that counts as a changed pixel
UNCHANGED_FRACTION = 0.001
STABLE_MS = 250
STABLE_POLL_S = 0.06


def font(size):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
              r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


class overlay_hidden:
    """Ask the overlay process to take its frame, tag and highlights off the screen while we capture.

    Needed on Windows too: the screen grab includes the frame's windows.
    """

    def __enter__(self):
        self.req = None
        import sc_overlay
        if not sc_overlay.is_running(core) or sc_overlay.capture_excluded(core):
            return self  # nothing on screen, or the overlay is invisible to captures already
        self.req = os.path.join(core.STATE_DIR, "capture.req")
        ack = os.path.join(core.STATE_DIR, "capture.ack")
        with open(self.req, "w") as f:
            f.write(str(time.time()))
        t0 = os.stat(self.req).st_mtime
        deadline = time.time() + 0.6
        while time.time() < deadline:
            try:
                if os.stat(ack).st_mtime >= t0:
                    break
            except OSError:
                pass
            time.sleep(0.015)
        time.sleep(0.03)  # the compositor needs a frame to drop the unmapped windows
        return self

    def __exit__(self, *_):
        if self.req:
            try:
                os.remove(self.req)
            except OSError:
                pass


def _grab_raw(c, rect):
    x0, y0 = max(c.sx, rect["x"]), max(c.sy, rect["y"])
    x1, y1 = min(c.sx + c.sw, rect["x"] + rect["w"]), min(c.sy + c.sh, rect["y"] + rect["h"])
    if x1 <= x0 or y1 <= y0:
        raise Fail("target is entirely off-screen")
    full = Image.new("RGB", (rect["w"], rect["h"]), (0, 0, 0))
    part = c.be.grab((x0, y0, x1, y1)).convert("RGB")
    full.paste(part, (x0 - rect["x"], y0 - rect["y"]))
    return full


def _clean_grab(c, rect):
    """X11, a window target: the window's own pixels, so the overlay is not in the picture and need not be
    hidden. None when that is not possible (no overlay running, no compositor, a menu or dialog above)."""
    t = c.st.get("target") or {}
    if t.get("kind") != "window" or not hasattr(c.be, "clean_grab"):
        return None
    import sc_overlay
    if not sc_overlay.is_running(core):
        return None  # nothing to hide: the plain grab is already clean
    try:
        return c.be.clean_grab(t["id"], rect)
    except Exception:
        return None


def grab(c, rect, hide=True):
    """`hide=False` is for the app's own previews: they need not be clean, so they never touch the overlay."""
    if not hide:
        return _grab_raw(c, rect)
    img = _clean_grab(c, rect)
    if img is not None:
        return img
    with overlay_hidden():
        return _grab_raw(c, rect)


def draw_grid(img, step_img, label_of, color=(255, 0, 160)):
    """Grid every `step_img` image pixels; label_of(pixel, axis) gives the printed coordinate."""
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(over)
    f = font(12)
    w, h = img.size
    pos = step_img
    while pos < w:
        dr.line([(pos, 0), (pos, h)], fill=color + (90,), width=1)
        txt = str(label_of(pos, "x"))
        dr.rectangle([pos + 1, 0, pos + 3 + 7 * len(txt), 14], fill=(255, 255, 255, 200))
        dr.text((pos + 2, 0), txt, fill=color + (255,), font=f)
        pos += step_img
    pos = step_img
    while pos < h:
        dr.line([(0, pos), (w, pos)], fill=color + (90,), width=1)
        txt = str(label_of(pos, "y"))
        dr.rectangle([0, pos + 1, 2 + 7 * len(txt), pos + 15], fill=(255, 255, 255, 200))
        dr.text((1, pos + 1), txt, fill=color + (255,), font=f)
        pos += step_img
    return Image.alpha_composite(img.convert("RGBA"), over).convert("RGB")


def ring(img, px, py, r=9, color=(255, 0, 0), label=None):
    dr = ImageDraw.Draw(img)
    dr.ellipse([px - r, py - r, px + r, py + r], outline=color, width=3)
    dr.line([(px - r - 5, py), (px + r + 5, py)], fill=color, width=1)
    dr.line([(px, py - r - 5), (px, py + r + 5)], fill=color, width=1)
    if label:
        dr.rectangle([px + r, py - r - 16, px + r + 14, py - r], fill=color)
        dr.text((px + r + 3, py - r - 16), label, fill=(255, 255, 255), font=font(13))


def save_shot(img, prefix="shot", png=False):
    """JPEG q80 by default: ~10x smaller than PNG and encoded in a few ms; PNG for crisp small text."""
    core.makedirs(core.SHOT_DIR)
    ext = "png" if png else "jpg"
    path = os.path.join(core.SHOT_DIR,
                        f"{time.strftime('%H%M%S')}-{int(time.time() * 1000) % 1000:03d}-{prefix}.{ext}")
    if png:
        img.save(path, compress_level=3)
    else:
        img.convert("RGB").save(path, "JPEG", quality=80)
    for old in sorted(os.listdir(core.SHOT_DIR))[:-core.KEEP_SHOTS]:
        try:
            os.remove(os.path.join(core.SHOT_DIR, old))
        except OSError:
            pass
    return path


def clear_shots():
    for d, names in ((core.SHOT_DIR, None), (core.STATE_DIR, [os.path.basename(THUMB_FILE)])):
        try:
            for n in names or os.listdir(d):
                try:
                    os.remove(os.path.join(d, n))
                except OSError:
                    pass
        except OSError:
            pass


def preview_for(c, points):
    """Image for the confirmation dialog: where on the real screen the action lands."""
    if not points:
        return None
    try:
        if len(points) == 1:
            x, y = points[0]
            rect = {"x": x - 200, "y": y - 120, "w": 400, "h": 240}
            img = grab(c, rect)
            ring(img, 200, 120, r=14)
            return img
        tgt = core.resolve_target(c)
        img = grab(c, tgt)
        k = min(1.0, 640 / max(img.size))
        img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
        for i, (x, y) in enumerate(points, 1):
            ring(img, (x - tgt["x"]) * k, (y - tgt["y"]) * k, r=10, label=str(i))
        return img
    except Exception:
        return None


# ---------------------------------------------------------------- change detection

def _thumb(img):
    return img.convert("RGB").reduce(THUMB_K) if min(img.size) >= THUMB_K else img.convert("RGB")


def changed_box(a, b):
    """(fraction of changed pixels, bbox in a/b pixels or None). Sizes must match."""
    diff = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > CHANGE_THRESHOLD else 0)
    hist = diff.histogram()
    frac = hist[255] / max(1, a.width * a.height)
    return frac, diff.getbbox()


GLOW_MARGIN = 60  # px of the window's edge the Windows glow (and its tag) may cover


def _stable_area(c, rect):
    """Windows: the glow lies on the window's edge band and breathes; leave that band out instead of
    hiding the overlay for every check (which made it blink after each action)."""
    import sc_overlay
    hl = c.st.get("highlight") or {}
    if not sc_overlay.glow_in_use(core) or hl.get("until", 0) >= time.time():
        return rect, True  # a pulsing highlight may sit anywhere: hide the overlay then
    m = GLOW_MARGIN
    if rect["w"] <= 3 * m or rect["h"] <= 3 * m:
        return rect, True
    return dict(rect, x=rect["x"] + m, y=rect["y"] + m, w=rect["w"] - 2 * m, h=rect["h"] - 2 * m), False


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def wait_stable(c, rect, max_ms):
    """Wait until the area stops changing (~250 ms still), at most max_ms. Returns (ms waited, settled)."""
    t0 = time.time()
    deadline = t0 + max(0, max_ms) / 1000
    prev, still_since, settled = None, None, False
    clean = _clean_grab(c, rect) is not None  # the window's own pixels: no glow in them, nothing to hide
    full = rect
    rect, hide = _stable_area(c, rect)
    with overlay_hidden() if hide and not clean else _nothing():  # on X11 the animated frame would never look still
        while True:
            core.check_paused()
            cur = _clean_grab(c, full) if clean else None
            cur = _thumb(cur if cur is not None else _grab_raw(c, rect))
            now = time.time()
            if prev is not None and prev.size == cur.size and changed_box(prev, cur)[0] < UNCHANGED_FRACTION:
                still_since = still_since or now
                if (now - still_since) * 1000 >= STABLE_MS:
                    settled = True
                    break
            else:
                still_since = None
            if now >= deadline:
                break
            prev = cur
            time.sleep(STABLE_POLL_S)
    return int((time.time() - t0) * 1000), settled


def _load_prev_thumb(c, key, size):
    meta = c.st.get("thumb") or {}
    if meta.get("target") != key or tuple(meta.get("size") or ()) != size:
        return None
    try:
        with Image.open(THUMB_FILE) as im:
            return im.convert("RGB")
    except OSError:
        return None


def _store_thumb(c, key, img):
    th = _thumb(img)
    core.makedirs(core.STATE_DIR)
    th.save(THUMB_FILE)
    c.st["thumb"] = {"target": key, "size": list(img.size), "time": time.time()}


# ---------------------------------------------------------------- shot

def take_shot(c, args):
    tgt = core.ensure_visible(c, core.resolve_target(c), args)
    max_side = getattr(args, "max", None) or c.st.get("max_side", core.DEFAULT_MAX_SIDE)
    s = core.scale_for(tgt, max_side)
    c.st["max_side"] = max_side
    region = getattr(args, "region", None)
    png = getattr(args, "png", False)
    if region:
        return _region_shot(c, tgt, s, region, png)
    img = grab(c, tgt)
    if s < 1.0:
        img = img.resize((round(tgt["w"] * s), round(tgt["h"] * s)), Image.LANCZOS)
    key = json.dumps(core.target_key(c.st.get("target")), sort_keys=True)
    prev = _load_prev_thumb(c, key, img.size) if getattr(args, "if_changed", False) else None
    c.st["last_shot"] = {"path": None, "w": img.width, "h": img.height, "scale": s,
                         "target_w": tgt["w"], "target_h": tgt["h"], "time": time.time()}
    _store_thumb(c, key, img)
    _print_head(tgt)
    crop = None
    if prev is not None:
        frac, box = changed_box(prev, _thumb(img))
        if frac < UNCHANGED_FRACTION:
            c.save()
            print(f"unchanged (less than {UNCHANGED_FRACTION:.1%} of pixels differ); no new image")
            return
        if box:
            m = 24
            x0, y0 = max(0, box[0] * THUMB_K - m), max(0, box[1] * THUMB_K - m)
            x1, y1 = min(img.width, box[2] * THUMB_K + m), min(img.height, box[3] * THUMB_K + m)
            if (x1 - x0) * (y1 - y0) < 0.5 * img.width * img.height:
                crop = (x0, y0, x1, y1)
    px, py = c.be.pointer()
    rel = ((px - tgt["x"]) * s, (py - tgt["y"]) * s)
    inside = 0 <= rel[0] < img.width and 0 <= rel[1] < img.height
    if getattr(args, "grid", False):
        img = draw_grid(img, getattr(args, "grid_step", 100), lambda p, _a: p)
    if inside and not getattr(args, "no_cursor", False):
        ring(img, *rel)
    if crop:
        img = img.crop(crop)
    path = save_shot(img, "diff" if crop else "shot", png)
    c.st["last_shot"]["path"] = path
    c.save()
    print(f"image: {path}")
    if crop:
        print(f"changed region only: {crop[0]},{crop[1]} {crop[2] - crop[0]}x{crop[3] - crop[1]} of "
              f"{c.st['last_shot']['w']}x{c.st['last_shot']['h']}; shot x = {crop[0]} + image x, "
              f"shot y = {crop[1]} + image y")
    else:
        print(f"size: {img.width}x{img.height} (target {tgt['w']}x{tgt['h']} px, scale {s:.3f})")
    print(f"pointer: {rel[0]:.0f},{rel[1]:.0f} (red circle)" if inside else "pointer: outside target")


def _region_shot(c, tgt, s, region, png):
    """A crop at native resolution; does not change the shot coordinate system."""
    x, y, w, h = core.clamp_rect(c, tgt, *region)
    rect = {"x": tgt["x"] + round(x / s), "y": tgt["y"] + round(y / s),
            "w": max(1, round(w / s)), "h": max(1, round(h / s))}
    img = grab(c, rect)
    if not c.st.get("last_shot"):  # coordinates mean something even without a full shot
        c.st["last_shot"] = {"path": None, "w": round(tgt["w"] * s), "h": round(tgt["h"] * s), "scale": s,
                             "target_w": tgt["w"], "target_h": tgt["h"], "time": time.time()}
    path = save_shot(img, "region", png)
    c.save()
    _print_head(tgt)
    print(f"image: {path}")
    print(f"region {x:g},{y:g} {w:g}x{h:g} (shot coordinates) at native resolution {img.width}x{img.height}; "
          f"shot x = {x:g} + image x * {s:.3f}, shot y = {y:g} + image y * {s:.3f}")


def _print_head(tgt):
    head = f"target: {tgt['kind']}"
    if tgt["kind"] == "window":
        head += f" 0x{tgt['id']:x} \"{tgt['title']}\""
    elif tgt["kind"] == "monitor":
        head += f" {tgt['name']}"
    print(head)


def zoom_image(c, tgt, args):
    """Magnified crop of shot area x y w h (clamped to the target), gridded in shot coordinates."""
    s = core.current_scale(c, tgt)
    zx, zy, zw, zh = core.clamp_rect(c, tgt, args.x, args.y, args.w, args.h)
    rect = {"x": tgt["x"] + round(zx / s), "y": tgt["y"] + round(zy / s),
            "w": max(1, round(zw / s)), "h": max(1, round(zh / s))}
    img = grab(c, rect)  # native pixels, not the downscaled shot
    up = min(args.max / max(rect["w"], rect["h"]), 4.0)
    if up != 1.0:
        img = img.resize((round(rect["w"] * up), round(rect["h"] * up)), Image.LANCZOS)
    k = up / s  # zoom-image pixels per shot pixel
    if not args.no_grid:
        def label(p, axis):
            v = (zx if axis == "x" else zy) + p / k
            return int(round(v)) if abs(v - round(v)) < 0.05 else round(v, 1)
        img = draw_grid(img, args.grid_step * k, label)
    path = save_shot(img, "zoom", getattr(args, "png", False))
    print(f"image: {path}")
    print(f"size: {img.width}x{img.height}; shot region {zx:g},{zy:g} {zw:g}x{zh:g} magnified {k:.2f}x")
    print("grid labels are SHOT coordinates: pass them straight to click/move")
