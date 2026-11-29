#!/usr/bin/env python3
"""ai-screen as an MCP server (stdio, no dependencies) — for agents that speak MCP instead of a shell.

Tools:
  screen        run one screenctl command, e.g. "see --role button", "click --text 'Sign in'"
  screen_batch  run several steps (one per line) with one permission check, stops at a failed `expect`
  screen_guide  how to work with the tool (the SKILL.md text)

Every command goes through screenctl in a child process, so the user's one-time "Allow"
for the window, the stop hotkey and every other safeguard apply exactly as from a shell.
Screenshots (`shot`, `zoom`, `--shot`) come back as images in the tool result.

Configure in your MCP client, e.g.:
  {"mcpServers": {"ai-screen": {"command": "python", "args": ["/path/to/ai-screen/scripts/mcp_server.py"]}}}
"""

import base64
import json
import os
import re
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCREENCTL = os.path.join(HERE, "screenctl.py")
SKILL_MD = next((p for p in (os.path.join(os.path.dirname(HERE), "SKILL.md"),  # skill folder
                             os.path.join(HERE, "SKILL.md"))                     # installed package
                 if os.path.exists(p)), os.path.join(HERE, "SKILL.md"))
PROTOCOL = "2025-06-18"
TIMEOUT_S = 300            # a permission dialog may wait up to dialog_timeout_s (max 600 is clamped by config)
MAX_OUTPUT = 60_000        # characters of text returned to the agent
MAX_IMAGE_BYTES = 8_000_000
BLOCKED = {"ui", "_app", "_overlay"}  # the app is the user's control panel; the rest are internal
IMAGE_RE = re.compile(r"^image: (.+\.(?:png|jpe?g))\s*$", re.M | re.I)

TOOLS = [
    {"name": "screen",
     "description": ("Run one ai-screen (screenctl) command in the user's chosen window. Examples: "
                     "\"select window firefox\", \"see\", \"page --grep price\", \"find 'Sign in'\", "
                     "\"click --text 'Sign in' --role button\", \"type --into Email user@mail.com\", "
                     "\"goto example.com\", \"mark --text 'Total'\", \"shot\", \"done\". "
                     "Read the screen_guide tool first. Exit codes: 0 ok, 2 error, 3 denied/stopped by the user "
                     "(stop and ask), 4 a find/wait/expect condition is not met (re-plan)."),
     "inputSchema": {"type": "object", "properties": {
         "command": {"type": "string", "description": "screenctl arguments, shell-quoted"},
         "stdin": {"type": "string", "description": "text for `type -` (long text, quotes, newlines)"}},
         "required": ["command"]}},
    {"name": "screen_batch",
     "description": ("Run several screenctl steps, one per line (POSIX quoting), as one action with one "
                     "permission check. Put `expect --text '…'` after steps that change the page: the batch "
                     "stops there with exit 4 and prints what is on screen. Not allowed inside: select, ui."),
     "inputSchema": {"type": "object", "properties": {
         "steps": {"type": "string", "description": "one command per line, e.g. \"click --text Next\\nexpect --text Done\""}},
         "required": ["steps"]}},
    {"name": "screen_guide",
     "description": "How to use ai-screen well (fast text-first workflow, rules, exit codes). Read once before use.",
     "inputSchema": {"type": "object", "properties": {}}},
]


# ---------------------------------------------------------------- running screenctl

def _run(argv, stdin_text=None):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run([sys.executable, SCREENCTL] + argv, input=stdin_text or "", capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, env=env, cwd=HERE)
    except subprocess.TimeoutExpired:
        return 2, "", f"error: screenctl did not finish in {TIMEOUT_S}s"
    return p.returncode, p.stdout, p.stderr


def _shot_dir():
    sys.path.insert(0, HERE)
    import sc_core
    return os.path.realpath(sc_core.SHOT_DIR)


def _images(text):
    """Screenshots named in screenctl's output. Only files inside ai-screen's own screenshot folder:
    the output also carries text read from the screen, and a page could print "image: <any path>"."""
    out, shots = [], _shot_dir()
    for path in IMAGE_RE.findall(text or "")[:4]:
        real = os.path.realpath(path.strip())
        if os.path.dirname(real) != shots:
            continue
        try:
            if os.path.getsize(real) > MAX_IMAGE_BYTES:
                continue
            with open(real, "rb") as f:
                data = f.read()
        except OSError:
            continue
        mime = "image/png" if path.lower().endswith(".png") else "image/jpeg"
        out.append({"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": mime})
    return out


def _result(code, out, err):
    text = (out or "") + (("\n" if out else "") + err if err else "")
    text = text.strip() or "(no output)"
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + f"\n… ({len(text) - MAX_OUTPUT} more characters cut)"
    text += f"\n[exit {code}]"
    content = [{"type": "text", "text": text}] + _images(out)
    return {"content": content, "isError": code not in (0, 4)}


def call_tool(name, args):
    args = args or {}
    if name == "screen_guide":
        try:
            with open(SKILL_MD, encoding="utf-8") as f:
                guide = f.read()
        except OSError as e:
            guide = f"SKILL.md not found: {e}"
        return {"content": [{"type": "text", "text": guide}], "isError": False}
    if name == "screen":
        try:
            argv = shlex.split(str(args.get("command", "")), posix=True)
        except ValueError as e:
            return _result(2, "", f"error: cannot parse the command: {e}")
        if not argv:
            return _result(2, "", "error: empty command")
        if argv[0] in BLOCKED or argv[0] == "batch":
            return _result(2, "", f"error: `{argv[0]}` is not available here"
                                  + (" (use the screen_batch tool)" if argv[0] == "batch" else ""))
        return _result(*_run(argv, args.get("stdin")))
    if name == "screen_batch":
        steps = str(args.get("steps", ""))
        if not steps.strip():
            return _result(2, "", "error: no steps")
        return _result(*_run(["batch"], steps))
    raise KeyError(name)


# ---------------------------------------------------------------- JSON-RPC over stdio

def _reply(msg_id, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(req):
    method, msg_id, params = req.get("method"), req.get("id"), req.get("params") or {}
    if msg_id is None:  # a notification (initialized, cancelled …): nothing to answer
        return
    if method == "initialize":
        return _reply(msg_id, {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                               "capabilities": {"tools": {}},
                               "serverInfo": {"name": "ai-screen", "version": _version()},
                               "instructions": "Call screen_guide once, then use screen / screen_batch."})
    if method == "ping":
        return _reply(msg_id, {})
    if method == "tools/list":
        return _reply(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        try:
            return _reply(msg_id, call_tool(params.get("name"), params.get("arguments")))
        except KeyError:
            return _reply(msg_id, error={"code": -32602, "message": f"unknown tool: {params.get('name')}"})
    return _reply(msg_id, error={"code": -32601, "message": f"method not found: {method}"})


def _version():
    try:
        with open(os.path.join(HERE, "sc_core.py"), encoding="utf-8") as f:
            m = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M)
        return m.group(1) if m else "?"
    except OSError:
        return "?"


def main():
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            _reply(None, error={"code": -32700, "message": "parse error"})
            continue
        try:
            handle(req)
        except Exception as e:  # never die on one bad request
            if isinstance(req, dict) and req.get("id") is not None:
                _reply(req["id"], error={"code": -32603, "message": f"internal error: {e}"})


if __name__ == "__main__":
    main()
