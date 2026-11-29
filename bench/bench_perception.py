"""How much does one "look at the window" cost: as text (ai-screen `see`) or as a screenshot?

usage:  python bench/bench_perception.py "Notepad" "Explorer" "Chrome" ...   (window title/process regexes)

For every matching window it measures, without touching the mouse or keyboard and without
saving anything it reads:
  text   - reading the window's controls through UI Automation / AT-SPI and formatting them the
           way `screenctl see` prints them; tokens estimated as characters / 4
  image  - grabbing the window and encoding it the way `screenctl shot` does (longest side 1280 px,
           JPEG); tokens estimated as width * height / 750 (Anthropic's formula for images)
Times are the median of a few runs in one process (the CLI adds ~0.15 s of Python start-up to both).
"""

import os
import re
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import sc_core as core  # noqa: E402
import sc_perceive as sp  # noqa: E402

RUNS = 5
MAX_SIDE = 1280


def find_windows(be, patterns):
    out = []
    for pat in patterns:
        rx = re.compile(pat, re.I)
        for w in be.clients():
            d = be.describe(w)
            if "hidden" not in d["state"] and rx.search(d["title"] + " " + d["class"]):
                out.append((pat, w, d))
                break
        else:
            print(f"no window matches {pat!r}", file=sys.stderr)
    return out


def text_cost(mod, wid, rect):
    s = min(1.0, MAX_SIDE / max(rect["w"], rect["h"]))

    def to_shot(p):
        return ((p[0] - rect["x"]) * s, (p[1] - rect["y"]) * s)

    times, lines, n = [], [], 0
    for _ in range(RUNS):
        t0 = time.perf_counter()
        els = mod.elements(wid)
        lines = [sp.format_line(i, e, to_shot) for i, e in enumerate(els, 1)]
        times.append(time.perf_counter() - t0)
        n = len(els)
    one = statistics.median(len(ln) for ln in lines) / 4 if lines else 0  # what `find 'label'` returns
    return statistics.median(times), round(len("\n".join(lines)) / 4), n, round(one)


def image_cost(c, rect):
    import io
    from PIL import Image
    import sc_images
    s = min(1.0, MAX_SIDE / max(rect["w"], rect["h"]))
    w, h = round(rect["w"] * s), round(rect["h"] * s)
    times = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        img = sc_images.grab(c, rect)
        if s < 1:
            img = img.resize((w, h), Image.LANCZOS)
        img.save(io.BytesIO(), "JPEG", quality=80)
        times.append(time.perf_counter() - t0)
    return statistics.median(times), round(w * h / 750)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    be = core.get_backend()
    mod = sp.backend()
    if not mod:
        sys.exit("no accessibility backend on this system")
    c = core.Ctx(be, {}, core.load_config())
    rows = []
    for pat, wid, d in find_windows(be, sys.argv[1:]):
        rect = {k: d[k] for k in ("x", "y", "w", "h")}
        tt, ttok, n, one = text_cost(mod, wid, rect)
        it, itok = image_cost(c, rect)
        rows.append((pat, n, tt, ttok, one, it, itok))
    print("| window | elements | whole window as text | one element (`find`) | screenshot (1280 px) |")
    print("|---|---|---|---|---|")
    for pat, n, tt, ttok, one, it, itok in rows:
        print(f"| {pat} | {n} | {tt * 1000:.0f} ms, ~{ttok} tokens | ~{one} tokens | {it * 1000:.0f} ms, ~{itok} tokens |")


if __name__ == "__main__":
    main()
