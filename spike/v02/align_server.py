"""Prototype tool surface for the alignment step: freehands/mcp_server.py's wire handling over an AlignStore
(align.py), started by a harness as its MCP server (align_probe.py points the Codex and ACP adapters at
this file). Same environment as the real server: FREEHANDS_DB and FREEHANDS_TOKEN. The session row's
role decides the tools: an `align` session of the reviewer gets the reviewer's, of the planner the
planner's; any other session gets today's tools unchanged, with get_task showing the criteria.
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from freehands import mcp_server, tools  # noqa: E402
import align  # noqa: E402

mcp_server.TOOLS = {**tools.TOOLS, **align.TOOLS}  # what tools/list describes; the store still checks every call


def allowed_for(role: str, purpose: str) -> list[str]:
    if purpose == "align":
        return align.BY_ROLE.get(role, [])
    return tools.callable_for(role, purpose)


def main() -> None:
    store = align.AlignStore(os.environ["FREEHANDS_DB"])
    token = os.environ.get("FREEHANDS_TOKEN", "")
    row = store._one("SELECT role, purpose FROM sessions WHERE token = ?", token)
    allowed = allowed_for(row["role"], row["purpose"]) if row else []
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            reply = mcp_server.handle(store, token, allowed, msg, allowed)
        except Exception as failure:  # the server keeps serving whatever one message did
            rid = msg.get("id") if isinstance(msg, dict) else None
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"{type(failure).__name__}: {failure}"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
