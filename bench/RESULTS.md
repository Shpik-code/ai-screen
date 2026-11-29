# What one look at a window costs

Measured with `python bench/bench_perception.py ...` on Windows 10, 2560×1440 at 125 % scaling,
Python 3.13. Median of 5 runs in one process. Tokens: text as characters / 4, images as
width × height / 750 at the 1280 px `shot` size. Reproduce it on your machine with the windows you care about.

| window | elements | whole window as text (`see`) | one element (`find`) | screenshot (1280 px) |
|---|---|---|---|---|
| Notepad | 24 | 22 ms, ~240 tokens | ~9 tokens | 50 ms, ~780 tokens |
| File Explorer | 127 | 220 ms, ~1420 tokens | ~10 tokens | 72 ms, ~1030 tokens |
| Calculator | 46 | 27 ms, ~480 tokens | ~10 tokens | 46 ms, ~360 tokens |
| Settings | 37 | 27 ms, ~460 tokens | ~11 tokens | 54 ms, ~1070 tokens |
| VS Code (Electron) | 247 | 298 ms, ~2920 tokens | ~10 tokens | 116 ms, ~1440 tokens |

## What this says, honestly

- Dumping a whole big window as text is **not** cheaper than a screenshot: File Explorer and VS Code
  cost more as text. For small windows text is two to three times cheaper.
- The real saving is that the agent rarely needs the whole window. `find 'Save'`, `see --filter` and
  `click --text 'Save'` return one line, about 10 tokens, with exact coordinates, instead of a picture
  the model has to look at and guess coordinates from.
- The screenshot column is only the capture. A screenshot-driven agent also spends model time reading
  the image and a turn per action; ai-screen sends several steps in one `batch` with checks.

A rough count for the demo task in the README (search, add to cart, check the toast, find the total):
a screenshot-per-step agent looks at about 5 images (~5,000 image tokens) over 5–6 model turns;
with ai-screen it is one `see` (~500 tokens) and one `batch` whose output is a few short lines,
in 2 turns. That is an estimate for this task, not a benchmark of agent success rates.
