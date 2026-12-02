"""Background mode: the extension relays the debugger protocol of the user's tab; off unless the user turns it on."""

import base64
import hashlib
import io
import json
import os
import socket
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import sc_bg  # noqa: E402
import sc_bridge  # noqa: E402


class ExtensionIdentityTest(unittest.TestCase):
    def test_id_comes_from_the_manifest_key_and_only_it_may_talk(self):
        with open(os.path.join(sc_bg.EXTENSION_DIR, "manifest.json")) as f:
            key = json.load(f)["key"]
        h = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
        self.assertEqual("".join(chr(ord("a") + int(c, 16)) for c in h), sc_bg.EXT_ID)
        self.assertEqual(sc_bg.host_manifest()["allowed_origins"], [f"chrome-extension://{sc_bg.EXT_ID}/"])
        self.assertEqual(sc_bg.host_manifest()["name"], sc_bg.HOST_NAME)


class KeysTest(unittest.TestCase):
    def test_editing_shortcut_carries_its_command(self):
        down, up = sc_bg.key_events("ctrl+a")
        self.assertEqual((down["type"], down["modifiers"], down["commands"]), ("rawKeyDown", 2, ["selectAll"]))
        self.assertNotIn("text", down)
        self.assertEqual(up["type"], "keyUp")

    def test_enter_and_letters_type_text(self):
        self.assertEqual(sc_bg.key_events("Return")[0]["text"], "\r")
        self.assertEqual(sc_bg.key_events("a")[0]["text"], "a")
        self.assertEqual(sc_bg.key_events("shift+Tab")[0]["modifiers"], 8)
        self.assertEqual(sc_bg.key_events("F5")[0]["windowsVirtualKeyCode"], 116)

    def test_unknown_key_fails_before_anything_is_pressed(self):
        with self.assertRaises(sc_bg.Fail):
            sc_bg.key_events("hyper+q")


class FramingTest(unittest.TestCase):
    def test_native_messages_round_trip(self):
        msg = {"op": "hello", "text": "Привет"}
        self.assertEqual(sc_bridge.read_message(io.BytesIO(sc_bridge.encode_message(msg))), msg)
        self.assertIsNone(sc_bridge.read_message(io.BytesIO(b"")))


class RoutingTest(unittest.TestCase):
    def ctx(self, on):
        c = mock.Mock()
        c.cfg = {"background_mode": on}
        return c

    def test_off_by_default_means_the_mouse(self):
        with mock.patch.object(sc_bg, "tab_for") as tab_for:
            self.assertIsNone(sc_bg.planner_for(self.ctx(False), "click", mock.Mock()))
            tab_for.assert_not_called()

    def test_on_with_a_connected_tab_goes_through_the_extension(self):
        tab = sc_bg.Tab(mock.Mock(), 7, "Chat")
        args = mock.Mock(text_q="Send", role=None, nth=None, button="left", count=1, cmd="click")
        with mock.patch.object(sc_bg.core, "resolve_target", return_value={"kind": "window"}), \
                mock.patch.object(sc_bg, "tab_for", return_value=tab):
            plan = sc_bg.planner_for(self.ctx(True), "click", args)
        self.assertIn("Chat", plan.text)

    def test_commands_it_does_not_know_stay_with_the_mouse(self):
        self.assertIsNone(sc_bg.planner_for(self.ctx(True), "select", mock.Mock()))

    def test_config_must_say_true(self):
        import sc_core
        with mock.patch("builtins.open", mock.mock_open(read_data='{"background_mode": "yes"}')):
            self.assertIs(sc_core.load_config()["background_mode"], False)


class TabForWindowTest(unittest.TestCase):
    """The tab the user sees in the allowed window: the active tab whose title starts the window title."""

    def test_active_tab_of_the_window(self):
        c = mock.Mock(cfg={"background_mode": True})
        tgt = {"kind": "window", "id": 1, "pid": 50, "class": "Yandex-browser",
               "title": "Мессенджер — тест 2 — Яндекс Браузер"}
        wins = [{"windowId": 1, "focused": False, "tabs": [{"tabId": 3, "active": True, "title": "Почта"}]},
                {"windowId": 2, "focused": True, "tabs": [{"tabId": 8, "active": False, "title": "Мессенджер — тест"},
                                                          {"tabId": 9, "active": True, "title": "Мессенджер — тест 2"}]}]
        fake = mock.Mock()
        fake.call.return_value = wins
        sc_bg._TAB.clear()
        with mock.patch.object(sc_bg, "bridges", return_value=[{"browser_pid": 50, "sock": "x"}]), \
                mock.patch.object(sc_bg, "Bridge", return_value=fake):
            tab = sc_bg.tab_for(c, tgt)
        self.assertEqual((tab.id, tab.title), (9, "Мессенджер — тест 2"))

    def test_firefox_is_never_driven_this_way(self):
        c = mock.Mock(cfg={"background_mode": True})
        with mock.patch.object(sc_bg, "bridges") as bridges:
            self.assertIsNone(sc_bg.tab_for(c, {"kind": "window", "class": "firefox", "title": "Почта — Mozilla Firefox"}))
            bridges.assert_not_called()


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "unix sockets")
class BridgeRelayTest(unittest.TestCase):
    def test_request_goes_to_the_extension_and_the_answer_comes_back(self):
        to_host_r, to_host_w = os.pipe()     # extension -> host (host's stdin)
        from_host_r, from_host_w = os.pipe()  # host -> extension (host's stdout)
        bridge = sc_bridge.Bridge(os.fdopen(to_host_r, "rb"), os.fdopen(from_host_w, "wb"))
        threading.Thread(target=bridge.pump, daemon=True).start()
        ext_in, ext_out = os.fdopen(from_host_r, "rb"), os.fdopen(to_host_w, "wb")

        def extension():
            req = sc_bridge.read_message(ext_in)
            ext_out.write(sc_bridge.encode_message({"id": req["id"], "ok": True, "result": {"echo": req["op"]}}))
            ext_out.flush()
        threading.Thread(target=extension, daemon=True).start()
        a, b = socket.socketpair()
        threading.Thread(target=sc_bridge.serve_client, args=(bridge, b), daemon=True).start()
        a.sendall(b'{"op": "windows"}\n')
        rep = json.loads(a.makefile("rb").readline())
        self.assertEqual(rep, {"ok": True, "result": {"echo": "windows"}})
        a.close()

    def test_tcp_fallback_drops_a_client_without_the_token(self):
        bridge = mock.Mock()
        a, b = socket.socketpair()
        t = threading.Thread(target=sc_bridge.serve_client, args=(bridge, b, "secret"), daemon=True)
        t.start()
        a.sendall(b'wrong\n{"op": "windows"}\n')
        t.join(2)
        self.assertEqual(a.recv(100), b"")  # closed, nothing answered
        bridge.call.assert_not_called()
        a.close()


if __name__ == "__main__":
    unittest.main()
