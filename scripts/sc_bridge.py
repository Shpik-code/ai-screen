"""Native messaging host of the ai-screen browser extension (background mode).

The browser starts this program itself when the extension connects, and talks to it over stdin/stdout
(4-byte length + JSON). It opens a socket only its user can use (folder 0700, socket 0600) in the
ai-screen state folder; screenctl sends requests there, they go to the extension and the answers come
back. No network port is opened. It exits when the browser closes the connection.
"""

import json
import os
import secrets
import socket
import struct
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sc_core as core  # noqa: E402

BRIDGES_DIR = os.path.join(core.STATE_DIR, "bridges")
REPLY_TIMEOUT_S = 30
MAX_MESSAGE = 64 * 1024 * 1024


def read_message(stream):
    head = stream.read(4)
    if len(head) < 4:
        return None
    n = struct.unpack("<I", head)[0]
    if n > MAX_MESSAGE:
        raise ValueError(f"message of {n} bytes")
    return json.loads(stream.read(n).decode("utf-8"))


def encode_message(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return struct.pack("<I", len(data)) + data


class Bridge:
    def __init__(self, inp, out):
        self.inp, self.out = inp, out
        self.lock = threading.Lock()
        self.waiting, self.replies = {}, {}
        self.next_id = 0
        self.hello = {}
        self.alive = True

    def send(self, obj):
        with self.lock:
            self.out.write(encode_message(obj))
            self.out.flush()

    def call(self, req):
        if not self.alive:
            return {"ok": False, "error": "the browser closed"}
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            ev = threading.Event()
            self.waiting[rid] = ev
        self.send(dict(req, id=rid))
        if not ev.wait(REPLY_TIMEOUT_S):
            self.waiting.pop(rid, None)
            return {"ok": False, "error": "the browser extension did not answer"}
        return self.replies.pop(rid, None) or {"ok": False, "error": "the browser closed"}

    def pump(self):
        """Messages from the extension: hello, and replies matched to the waiting calls."""
        try:
            while True:
                msg = read_message(self.inp)
                if msg is None:
                    break
                if msg.get("op") == "hello":
                    self.hello = msg
                    continue
                ev = self.waiting.pop(msg.get("id"), None)
                if ev is not None:
                    self.replies[msg["id"]] = msg
                    ev.set()
        finally:
            self.alive = False
            for ev in list(self.waiting.values()):
                ev.set()


def serve_client(bridge, conn, token=None):
    with conn, conn.makefile("rwb") as f:
        if token is not None:  # TCP fallback: the first line must be the token from the 0600 info file
            if not secrets.compare_digest(f.readline().strip().decode("utf-8", "replace"), token):
                return
        for line in f:
            try:
                rep = dict(bridge.call(json.loads(line)))
            except ValueError as e:
                rep = {"ok": False, "error": f"bad request: {e}"}
            rep.pop("id", None)
            f.write(json.dumps(rep, ensure_ascii=False).encode("utf-8") + b"\n")
            f.flush()


def main():
    core.makedirs(BRIDGES_DIR)
    os.chmod(BRIDGES_DIR, 0o700)
    bridge = Bridge(sys.stdin.buffer, sys.stdout.buffer)
    me = os.getpid()
    sock_path = os.path.join(BRIDGES_DIR, f"{me}.sock")
    info_path = os.path.join(BRIDGES_DIR, f"{me}.json")
    token, port = None, None
    if hasattr(socket, "AF_UNIX"):
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(sock_path)
        finally:
            os.umask(old)
    else:  # Windows without unix sockets: loopback only, and a secret only this user can read
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        port, token = srv.getsockname()[1], secrets.token_hex(24)
    srv.listen(4)
    threading.Thread(target=bridge.pump, daemon=True).start()
    t0 = time.time()
    while not bridge.hello and bridge.alive and time.time() - t0 < 5:
        time.sleep(0.05)
    fd = os.open(info_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"pid": me, "port": port, "token": token, "browser_pid": os.getppid(), "origin": sys.argv[1] if len(sys.argv) > 1 else "",
                   "ua": bridge.hello.get("ua", ""), "version": bridge.hello.get("version", ""),
                   "started": time.time()}, f)
    srv.settimeout(0.5)
    try:
        while bridge.alive:
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            threading.Thread(target=serve_client, args=(bridge, conn, token), daemon=True).start()
    finally:
        srv.close()
        for p in (sock_path, info_path):
            try:
                os.remove(p)
            except OSError:
                pass


if __name__ == "__main__":
    main()
