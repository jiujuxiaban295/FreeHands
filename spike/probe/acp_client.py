"""Minimal Agent Client Protocol (ACP) client for harness smoke tests. Standard library only.

Spawns an agent's ACP stdio server, opens one session with an MCP server attached through
`session/new` (so nothing is written to the agent's own config), sends one prompt, and prints
a compact trace of what came back.

Permission requests are answered here, as an orchestrator would: a call is allowed once only
when it targets a tool named in --allow; anything else is rejected.

usage: acp_client.py --cwd DIR --mcp NAME=COMMAND,ARG,... [--env K=V ...] [--allow TOOL ...]
                     --prompt TEXT -- AGENT_COMMAND [ARGS...]
"""
import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cwd", required=True)
    ap.add_argument("--mcp", required=True)
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--timeout", type=float, default=180)
    ap.add_argument("--raw", help="write every raw line from the agent to this file")
    ap.add_argument("agent", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    agent = a.agent[1:] if a.agent[:1] == ["--"] else a.agent

    name, _, rest = a.mcp.partition("=")
    command, *margs = rest.split(",")
    mcp = {"name": name, "command": command, "args": margs,
           "env": [{"name": k, "value": v} for k, v in (e.split("=", 1) for e in a.env)]}

    proc = subprocess.Popen(agent, cwd=a.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1)
    inbox: queue.Queue = queue.Queue()
    raw = open(a.raw, "w", encoding="utf-8") if a.raw else None

    def pump():
        for line in proc.stdout:
            if raw:
                raw.write(line)
                raw.flush()
            line = line.strip()
            if line:
                try:
                    inbox.put(json.loads(line))
                except ValueError:
                    print("non-json line:", line[:160])
        inbox.put(None)

    threading.Thread(target=pump, daemon=True).start()
    threading.Thread(target=lambda: [None for _ in proc.stderr], daemon=True).start()

    next_id = [0]
    text: list[str] = []
    deadline = time.time() + a.timeout

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def on_request(msg):
        """A request from the agent to us."""
        method, params = msg["method"], msg.get("params") or {}
        if method == "session/request_permission":
            call = params.get("toolCall") or {}
            label = json.dumps(call, ensure_ascii=False)
            options = params.get("options") or []
            wanted = any(tool in label for tool in a.allow)
            kind = "allow_once" if wanted else "reject_once"
            option = next((o for o in options if o.get("kind") == kind), None)
            print(f"  permission request: {call.get('title') or call.get('toolCallId')!r} "
                  f"options={[o.get('kind') for o in options]} -> {kind if option else 'cancelled'}")
            outcome = ({"outcome": "selected", "optionId": option["optionId"]} if option
                       else {"outcome": "cancelled"})
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
        else:
            print(f"  agent asked for {method}; refusing (not offered by this client)")
            send({"jsonrpc": "2.0", "id": msg["id"],
                  "error": {"code": -32601, "message": f"{method} not supported"}})

    def on_update(params):
        update = params.get("update") or {}
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            text.append((update.get("content") or {}).get("text", ""))
        elif kind in ("tool_call", "tool_call_update"):
            print(f"  {kind}: title={update.get('title')!r} kind={update.get('kind')!r} "
                  f"status={update.get('status')!r} rawInput={json.dumps(update.get('rawInput'), ensure_ascii=False)}")
        elif kind not in ("agent_thought_chunk", "available_commands_update", "usage_update"):
            print(f"  update: {kind} {json.dumps(update, ensure_ascii=False)[:200]}")

    def call(method, params):
        next_id[0] += 1
        rid = next_id[0]
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            try:
                msg = inbox.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                raise TimeoutError(f"no reply to {method}")
            if msg is None:
                raise RuntimeError(f"agent exited during {method} (code {proc.poll()})")
            if "method" in msg and "id" in msg:
                on_request(msg)
            elif "method" in msg:
                if msg["method"] == "session/update":
                    on_update(msg.get("params") or {})
            elif msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(f"{method} failed: {json.dumps(msg['error'], ensure_ascii=False)[:400]}")
                return msg.get("result") or {}

    try:
        init = call("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "smoke-test", "version": "0.0.1"},
        })
        print("initialize ok: protocolVersion", init.get("protocolVersion"),
              "| agent", json.dumps(init.get("agentInfo"), ensure_ascii=False),
              "| capabilities", json.dumps(init.get("agentCapabilities"), ensure_ascii=False)[:300],
              "| authMethods", [m.get("id") for m in init.get("authMethods") or []])
        session = call("session/new", {"cwd": os.path.abspath(a.cwd), "mcpServers": [mcp]})
        print("session/new ok:", session.get("sessionId"), "| extra keys", [k for k in session if k != "sessionId"])
        result = call("session/prompt", {"sessionId": session["sessionId"],
                                         "prompt": [{"type": "text", "text": a.prompt}]})
        print("session/prompt result:", json.dumps(result, ensure_ascii=False)[:300])
        print("agent text:", "".join(text).strip()[:400])
    except Exception as exc:
        print("FAILED:", exc)
        return 1
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
