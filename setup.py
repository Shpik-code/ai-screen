"""Packaging glue: the skill keeps SKILL.md and the icons at its root (where agents look for them);
the wheel needs them inside the package, so they are copied in at build time."""
import os
import shutil

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = os.path.dirname(os.path.abspath(__file__))


class BuildPy(build_py):
    def run(self):
        super().run()
        dest = os.path.join(self.build_lib, "ai_screen")
        shutil.copy2(os.path.join(ROOT, "SKILL.md"), dest)
        shutil.copytree(os.path.join(ROOT, "assets"), os.path.join(dest, "assets"), dirs_exist_ok=True)
        shutil.copytree(os.path.join(ROOT, "browser-extension"), os.path.join(dest, "browser-extension"),
                        dirs_exist_ok=True)


setup(cmdclass={"build_py": BuildPy})
