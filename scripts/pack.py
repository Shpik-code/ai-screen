#!/usr/bin/env python3
"""Build a portable zip of the skill: ai-screen-<version>.zip with one top-level folder."""

import argparse
import os
import re
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", "__pycache__", "dist", ".venv", "pydeps", "tests"}
SKIP_FILES = {".DS_Store", "config.json"}  # the packer's own settings stay home
EXECUTABLE = {"scripts/screenctl", "scripts/screenctl.py", "scripts/pack.py", "scripts/ai-screen-bridge", "install.sh"}


def version():
    with open(os.path.join(ROOT, "scripts", "sc_core.py"), encoding="utf-8") as f:
        m = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M)
    return m.group(1) if m else "dev"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-o", "--out", default=os.path.join(ROOT, "dist"), help="output directory")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    name = "ai-screen"
    path = os.path.join(args.out, f"{name}-{version()}.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for fn in sorted(filenames):
                if fn in SKIP_FILES or fn.endswith(".pyc"):
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
                info = zipfile.ZipInfo.from_file(full, f"{name}/{rel}")
                # keep the exec bit for unzip on Linux, whatever machine packed it
                info.external_attr = ((0o755 if rel in EXECUTABLE else 0o644) | 0o100000) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with open(full, "rb") as f:
                    z.writestr(info, f.read())
    print(path)


if __name__ == "__main__":
    main()
