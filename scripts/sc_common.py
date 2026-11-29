"""Errors shared by screenctl and its backends."""


class Fail(Exception):
    """Expected failure: printed as `error: ...`, exit code 2."""


class Denied(Fail):
    """The user refused (or did not answer): exit code 3."""
