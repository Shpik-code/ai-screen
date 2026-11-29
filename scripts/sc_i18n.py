"""Language of what the person at the screen reads: consent requests, dialogs, the frame, the app.

English by default. config.json "language": "auto" (the OS UI language), "en" or "ru".
The agent-facing CLI output is always English.

    from sc_i18n import T
    T("Allow", "Разрешить")   # -> the text in the current language
"""

import os
import sys

LANGUAGES = ("en", "ru")
_current = None  # set by configure(); detected lazily otherwise


def detect_os_language():
    """'ru' when the OS UI is Russian, else 'en'."""
    if sys.platform == "win32":
        try:
            import ctypes
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return "ru" if (lang_id & 0x3FF) == 0x19 else "en"  # PRIMARYLANGID == LANG_RUSSIAN
        except Exception:
            return "en"
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        value = os.environ.get(var, "")
        if value:
            return "ru" if value.lower().startswith("ru") else "en"
    return "en"


def resolve(setting):
    """A config value ('auto' / 'en' / 'ru' / anything) -> 'en' or 'ru'."""
    setting = (setting or "auto").lower()
    if setting in LANGUAGES:
        return setting
    return detect_os_language()


def configure(setting):
    global _current
    _current = resolve(setting)
    return _current


def current():
    global _current
    if _current is None:
        _current = detect_os_language()
    return _current


def T(en, ru):
    """The text in the current language."""
    return ru if current() == "ru" else en
