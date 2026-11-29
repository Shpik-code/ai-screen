"""The app window opened for an agent closes itself when the agent is finished; one the user opened stays."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import sc_app  # noqa: E402

NOW = 1_000_000.0


class FakeCore:
    def __init__(self):
        self.st = {}

    def load_state(self):
        return dict(self.st)


class AutoCloseTest(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()

    def test_window_opened_by_the_user_never_closes_itself(self):
        c = sc_app.AutoClose(self.core, agent=False)
        self.assertFalse(c.should_close(True, NOW))
        self.assertFalse(c.should_close(False, NOW + 60))

    def test_closes_a_few_seconds_after_the_agent_is_done(self):
        c = sc_app.AutoClose(self.core, agent=True)
        self.assertFalse(c.should_close(False, NOW))            # no request seen yet: it is still starting
        self.assertFalse(c.should_close(True, NOW + 1))         # the request is on screen
        self.core.st = {"grant": {"until": NOW + 600}, "active_until": NOW + 600}
        self.assertFalse(c.should_close(False, NOW + 5))        # allowed: the agent is working
        self.core.st = {"active_until": 0}                       # `done`
        self.assertFalse(c.should_close(False, NOW + 10))
        self.assertFalse(c.should_close(False, NOW + 12))
        self.assertTrue(c.should_close(False, NOW + 13.1))

    def test_a_short_gap_after_the_answer_does_not_close_it(self):
        c = sc_app.AutoClose(self.core, agent=True)
        c.should_close(True, NOW)
        self.assertFalse(c.should_close(False, NOW + 1))        # answered, grant not written yet
        self.core.st = {"active_until": NOW + 600}
        self.assertFalse(c.should_close(False, NOW + 2))
        self.assertFalse(c.should_close(False, NOW + 100))

    def test_denied_request_closes_the_window_too(self):
        c = sc_app.AutoClose(self.core, agent=True)
        c.should_close(True, NOW)
        self.assertFalse(c.should_close(False, NOW + 1))
        self.assertTrue(c.should_close(False, NOW + 4.5))

    def test_user_opening_it_from_the_menu_keeps_it(self):
        c = sc_app.AutoClose(self.core, agent=True)
        c.should_close(True, NOW)
        c.user_opened()
        self.assertFalse(c.should_close(False, NOW + 60))


if __name__ == "__main__":
    unittest.main()
