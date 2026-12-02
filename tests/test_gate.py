"""The permission gate: when it asks the user, when an earlier "Allow" covers a request, and that "no" stops."""

import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import sc_core as core  # noqa: E402
import sc_gate  # noqa: E402
from sc_common import Denied  # noqa: E402
from sc_core import Plan  # noqa: E402
from test_core import OTHER, TARGET, StateDirCase  # noqa: E402

WINDOW = {"kind": "window", "id": TARGET, "pid": 111, "ptime": 5}
OTHER_WINDOW = {"kind": "window", "id": OTHER, "pid": 222, "ptime": 7}


def action():
    return Plan("Click", lambda: None, label="click 1,1")


def select(target):
    return Plan("Choose", lambda: None, select=True, label="select window", target=target)


class GateCase(StateDirCase):
    def setUp(self):
        super().setUp()
        self.asked = []
        self.answer = True

        def fake_ask(c, plans, body, target, rect):
            self.asked.append([p.label for p in plans])
            return self.answer, "test"

        for p in (mock.patch.object(sc_gate, "ask_in_app", fake_ask),
                  mock.patch.object(sc_gate, "hotkey_text", lambda cfg: "Ctrl+Alt+Q"),
                  mock.patch.object(sc_gate.time, "sleep", lambda *_: None)):
            p.start()
            self.addCleanup(p.stop)

    def gate_ctx(self, grant=None, confirm="window"):
        c = self.ctx(**({"grant": grant} if grant else {}))
        c.cfg = dict(c.cfg, confirm=confirm)
        c.be.marker = lambda pts: (lambda: None)
        return c

    @staticmethod
    def grant(scope):
        key = core.target_key(scope)
        return {"target": key, "scope": key, "until": time.time() + 600}


class GateTest(GateCase):
    def test_action_inside_the_granted_window_is_not_asked(self):
        c = self.gate_ctx(grant=self.grant(WINDOW))
        sc_gate.gate(c, [action()])
        self.assertEqual(self.asked, [])
        self.assertEqual(c.approved_by, "grant")

    def test_screen_grant_covers_switching_to_a_window(self):
        c = self.gate_ctx(grant=self.grant({"kind": "screen"}))
        sc_gate.gate(c, [select(OTHER_WINDOW)])
        self.assertEqual(self.asked, [])
        self.assertTrue(c.st.get("grant_transfer"))

    def test_window_grant_does_not_cover_another_window(self):
        c = self.gate_ctx(grant=self.grant(WINDOW))
        sc_gate.gate(c, [select(OTHER_WINDOW)])
        self.assertEqual(self.asked, [["select window"]])

    def test_select_without_a_grant_asks(self):
        c = self.gate_ctx()
        sc_gate.gate(c, [select(WINDOW)])
        self.assertEqual(self.asked, [["select window"]])
        self.assertTrue(c.st.get("grant_pending"))

    def test_expired_grant_asks_again(self):
        g = self.grant(WINDOW)
        g["until"] = time.time() - 1
        c = self.gate_ctx(grant=g)
        sc_gate.gate(c, [action()])
        self.assertEqual(len(self.asked), 1)

    def test_each_mode_always_asks(self):
        c = self.gate_ctx(grant=self.grant(WINDOW), confirm="each")
        sc_gate.gate(c, [action()])
        self.assertEqual(len(self.asked), 1)

    def test_deny_raises_denied(self):
        self.answer = False
        c = self.gate_ctx()
        with self.assertRaises(Denied):
            sc_gate.gate(c, [select(WINDOW)])
        self.assertNotIn("grant_pending", c.st)

    def test_after_a_stop_the_next_command_asks_again_and_allow_lifts_it(self):
        c = self.gate_ctx(grant=self.grant(WINDOW))
        core.set_paused(True, "panel")
        c.st = core.load_state()  # the stop dropped the grant
        sc_gate.gate(c, [action()])
        self.assertEqual(self.asked, [["click 1,1"]])
        self.assertFalse(core.is_paused())

    def test_after_a_stop_deny_keeps_it(self):
        c = self.gate_ctx(grant=self.grant(WINDOW))
        core.set_paused(True, "panel")
        self.answer = False
        with self.assertRaises(Denied):
            sc_gate.gate(c, [action()])
        self.assertTrue(core.is_paused())

    def test_a_live_grant_does_not_skip_the_question_after_a_stop(self):
        c = self.gate_ctx(grant=self.grant(WINDOW))
        with open(core.PAUSE_FILE, "w") as f:  # a stop set while this command already held the grant
            f.write("0 hotkey")
        sc_gate.gate(c, [action()])
        self.assertEqual(len(self.asked), 1)

    def test_resume_is_never_auto_approved(self):
        c = self.gate_ctx(grant=self.grant({"kind": "screen"}))
        sc_gate.gate(c, [Plan("Resume", lambda: None, select=True, label="resume")], allow_paused=True)
        self.assertEqual(self.asked, [["resume"]])

    def test_asking_marker_exists_only_while_asking(self):
        seen = []

        def ask(c, plans, body, target, rect):
            seen.append(core.asking_now())
            return True, "test"

        with mock.patch.object(sc_gate, "ask_in_app", ask):
            sc_gate.gate(self.gate_ctx(), [select(WINDOW)])
        self.assertEqual(seen, [True])
        self.assertFalse(core.asking_now())


class InternalErrorTest(StateDirCase):
    def test_unexpected_exception_exits_2_and_is_logged(self):
        import screenctl
        with mock.patch.object(screenctl, "log", lambda msg: self.logged.append(msg)), \
                self.assertRaises(SystemExit) as cm:
            self.logged = []
            try:
                raise KeyError("boom")
            except KeyError as e:
                screenctl.internal_error(e)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("KeyError", self.logged[0])


if __name__ == "__main__":
    unittest.main()
