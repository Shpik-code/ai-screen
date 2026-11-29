"""ai-screen: let AI agents work in any open window (Windows, Linux X11) with one-time per-window consent.

The modules import each other as top-level names (`import sc_core`), the way they run from a
skill folder; when installed as the `ai_screen` package, this folder is put on sys.path first.
"""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
