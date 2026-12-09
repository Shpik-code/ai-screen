"""Errors shared by screenctl and its backends."""

OVERLAY_PROP = "_AI_SCREEN_OVERLAY"  # X11 property on every overlay window; a capture skips them


class Fail(Exception):
    """Expected failure: printed as `error: ...`, exit code 2."""


class Denied(Fail):
    """The user refused (or did not answer): exit code 3."""
