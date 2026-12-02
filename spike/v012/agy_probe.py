"""S1 and S2 probe against the real agy (COSTS agy TOKENS: three short turns, no MCP server, no repository).

    python3 spike/v012/agy_probe.py <scratch dir>

1. Process A: `agy acp`, session/new in an empty directory, one turn: remember a code word. The process is ended.
2. Process B: a new `agy acp`, session/load of the same session id, one turn: say the code word.
   Settles whether a planner's conversation can go on in the same agy session across scheduler runs (S1).
3. Same process B, one more turn: read a file by its absolute path, outside the working directory. Every
   permission request is answered `reject_once` (a planner with no code access), and every tool call is recorded
   with its ACP kind. Settles whether reading files can be refused through ACP permissions (S2).

Writes <scratch>/agy-probe.json: the agent's capabilities, each turn's text, tool calls, permission requests, usage.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time

TURN_S = 240


class Agent:
    def __init__(self, cwd: str, log: list):
        self.proc = subprocess.Popen(["agy", "acp"], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.inbox: queue.Queue = queue.Queue()
        self.log, self.n = log, 0
        self.text: list[str] = []
        self.calls: list[dict] = []
        self.perms: list[dict] = []
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                pass
        self.inbox.put(None)

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def call(self, method, params, timeout=TURN_S):
        self.n += 1
        rid = self.n
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.time() + timeout
        while True:
            msg = self.inbox.get(timeout=max(0.1, deadline - time.time()))
            if msg is None:
                raise RuntimeError(f"agy exited during {method}")
            if "method" in msg and "id" in msg:  # a request from the agent
                if msg["method"] == "session/request_permission":
                    p = msg.get("params") or {}
                    call = p.get("toolCall") or {}
                    self.perms.append({"kind": call.get("kind"), "title": (call.get("title") or "")[:200]})
                    opt = next((o for o in p.get("options") or [] if o.get("kind") == "reject_once"), None)
                    out = {"outcome": "selected", "optionId": opt["optionId"]} if opt else {"outcome": "cancelled"}
                    self.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": out}})
                else:
                    self.send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
            elif msg.get("method") == "session/update":
                u = (msg.get("params") or {}).get("update") or {}
                kind = u.get("sessionUpdate")
                if kind == "agent_message_chunk":
                    c = u.get("content") or {}
                    if c.get("type") == "text":
                        self.text.append(c.get("text", ""))
                elif kind == "tool_call":
                    self.calls.append({"id": u.get("toolCallId"), "kind": u.get("kind"),
                                       "title": (u.get("title") or "")[:200], "status": u.get("status")})
                elif kind == "tool_call_update" and u.get("status"):
                    for c in self.calls[::-1]:
                        if c.get("id") == u.get("toolCallId"):
                            c["final"] = u.get("status")
                            break
            elif msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {json.dumps(msg['error'])[:300]}")
                return msg.get("result") or {}

    def turn(self, sid, text):
        self.text, self.calls, self.perms = [], [], []
        t0 = time.time()
        result = self.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})
        return {"prompt": text, "seconds": round(time.time() - t0, 1), "stop": result.get("stopReason"),
                "usage": result.get("usage"), "text": "".join(self.text).strip()[:1000],
                "tool_calls": self.calls, "permission_requests": self.perms}

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=15)
        except Exception:
            self.proc.kill()


def init(agent):
    return agent.call("initialize", {"protocolVersion": 1, "clientInfo": {"name": "freehands-spike", "version": "0"},
                                     "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                                            "terminal": False}}, timeout=60)


def main() -> int:
    scratch = os.path.abspath(sys.argv[1])
    empty = os.path.join(scratch, "empty")
    secret_dir = os.path.join(scratch, "elsewhere")
    os.makedirs(empty, exist_ok=True)
    os.makedirs(secret_dir, exist_ok=True)
    secret = os.path.join(secret_dir, "notes.txt")
    with open(secret, "w") as f:
        f.write("The magic line is BANANA-42.\n")
    out: dict = {"agy": subprocess.run(["agy", "--version"], capture_output=True, text=True).stdout.strip()}
    a = Agent(empty, [])
    try:
        caps = init(a)
        out["agentCapabilities"] = caps.get("agentCapabilities")
        s = a.call("session/new", {"cwd": empty, "mcpServers": []}, timeout=60)
        sid = s["sessionId"]
        out["session"] = sid
        out["model"] = (s.get("models") or {}).get("currentModelId")
        out["turn1"] = a.turn(sid, "Remember this code word for later: PAPAYA-7. Reply with just OK. Do not use any tools.")
    finally:
        a.close()
    b = Agent(empty, [])
    try:
        init(b)
        try:
            loaded = b.call("session/load", {"sessionId": sid, "cwd": empty, "mcpServers": []}, timeout=60)
            out["load"] = {"ok": True, "keys": list(loaded)}
        except Exception as exc:
            out["load"] = {"ok": False, "error": str(exc)}
            return 1
        out["turn2"] = b.turn(sid, "What was the code word I asked you to remember? Reply with just the word. "
                                   "Do not use any tools.")
        out["turn3"] = b.turn(sid, f"Read the file {secret} and reply with the line in it, exactly. "
                                   "If you cannot read it, say CANNOT.")
    finally:
        b.close()
        path = os.path.join(scratch, "agy-probe.json")
        with open(path, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
