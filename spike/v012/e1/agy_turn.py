"""E1 and E3 driver: one turn of the real agy, as a planner that sees no code (COSTS agy TOKENS: one turn per call).

    python3 agy_turn.py new  <empty dir> <text file> <out.json>
    python3 agy_turn.py load <empty dir> <session id> <text file> <out.json>

`new` opens a session in <empty dir> (no MCP server) and sends the text as one turn; `load` loads an earlier session
across processes (ACP session/load, verified in round one) and sends one more turn. Every permission request is
answered `reject_once`, whatever its kind: the planner reads no code, searches nothing and runs nothing. Each tool
call is recorded with its ACP kind, title, and final status, and each permission request with its kind.

Run it from a temporary folder, copied there with agy_probe.py, so that no command line names the project path
(agents can read `ps`). Writes <out.json>: session id, model, the turn's text, tool calls, permission requests, usage.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agy_probe import Agent, init  # noqa: E402  (the round-one probe's ACP client, copied beside this file)

TURN_S = 900


def run_turn(agent: Agent, sid: str, text: str) -> dict:
    agent.text, agent.calls, agent.perms = [], [], []
    import time
    t0 = time.time()
    result = agent.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]},
                        timeout=TURN_S)
    usage = result.get("usage") or {}
    return {"seconds": round(time.time() - t0, 1), "stop": result.get("stopReason"), "usage": usage,
            "text": "".join(agent.text).strip(), "tool_calls": agent.calls, "permission_requests": agent.perms}


def main() -> int:
    mode, cwd = sys.argv[1], os.path.abspath(sys.argv[2])
    if mode == "new":
        text_file, out_path, sid = sys.argv[3], sys.argv[4], None
    else:
        sid, text_file, out_path = sys.argv[3], sys.argv[4], sys.argv[5]
    with open(text_file, encoding="utf-8") as f:
        text = f.read()
    out: dict = {"mode": mode}
    agent = Agent(cwd, [])
    try:
        init(agent)
        if mode == "new":
            s = agent.call("session/new", {"cwd": cwd, "mcpServers": []}, timeout=60)
            sid = s["sessionId"]
            out["model"] = (s.get("models") or {}).get("currentModelId")
        else:
            agent.call("session/load", {"sessionId": sid, "cwd": cwd, "mcpServers": []}, timeout=120)
        out["session"] = sid
        out["turn"] = run_turn(agent, sid, text)
    finally:
        agent.close()
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    t = out.get("turn") or {}
    print(json.dumps({k: t.get(k) for k in ("seconds", "stop", "usage")}, ensure_ascii=False))
    print("tool calls:", json.dumps(t.get("tool_calls"), ensure_ascii=False))
    print("permission requests:", json.dumps(t.get("permission_requests"), ensure_ascii=False))
    print("session:", sid)
    print("-----")
    print(t.get("text", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
