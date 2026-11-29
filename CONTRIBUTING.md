# Contributing

Issues and pull requests are welcome.

- Run the tests before sending a change: `python -m unittest discover -s tests`. They need no display
  and run on Windows and Linux.
- Keep the dependencies minimal: the core needs only Pillow (plus python-xlib on Linux). Windows
  APIs are called through `ctypes`.
- Never add a way to turn the consent request off or to make the agent click it. Changes to the
  permission flow (`sc_gate.py`, `sc_core.py`, `sc_guard.py`) need a test.
- User-facing strings go through `sc_i18n.py` (English and Russian).
- Security problems: see [SECURITY.md](SECURITY.md).
