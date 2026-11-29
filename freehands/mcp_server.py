"""Stdio MCP server exposing the store's actions as tools. Standard library only.

One server process serves one harness session. The scheduler starts the harness with two
environment variables and nothing else that says who the agent is:

    FREEHANDS_DB     path of the SQLite store
    FREEHANDS_TOKEN  the session token the scheduler issued

Role, purpose, requirement and task are read from the session row the token names, so a
model cannot claim to be someone else or to work on another task. A refusal comes back as an
MCP error result whose text tells the agent what to do instead.
"""

from __future__ import annotations

import json
import os
import signal
import sys

if not __package__:  # started by path, as harnesses do: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from freehands.store import RuleError, Store
from freehands.tools import TOOLS, callable_for, tools_for


def handle(store: Store, token: str, allowed: list[str], msg, listed: list[str] | None = None) -> dict | None:
    listed = allowed if listed is None else listed
    if not isinstance(msg, dict):  # batches and other shapes are not part of what harnesses send
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "expected one JSON-RPC object"}}
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params")
    params = params if isinstance(params, dict) else {}
    if rid is None:
        return None  # a notification
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "onto", "version": "0.1.0"}}
    elif method == "tools/list":
        result = {"tools": [TOOLS[name] for name in allowed if name in listed]}
    elif method == "tools/call":
        args = params.get("arguments")
        result = call(store, token, allowed, params.get("name"), args if isinstance(args, dict) else {})
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def text(body: str, error: bool) -> dict:
    return {"content": [{"type": "text", "text": body}], "isError": error}


def call(store: Store, token: str, allowed: list[str], name: str, args: dict) -> dict:
    if name not in allowed:
        return text(f"`{name}` is not available in this session.", True)
    try:
        result = store.act_session(token, name, **args)
    except RuleError as refusal:
        return text(f"Refused: {refusal}", True)
    except Exception as failure:  # never let one bad call take the whole tool surface down
        return text(f"Error: {type(failure).__name__}: {failure}", True)
    _test_kill(name)
    return text(json.dumps(result, ensure_ascii=False), False)


_calls: dict[str, int] = {}


def _test_kill(action: str) -> None:
    """Test hook: FREEHANDS_TEST_KILL="mark_fixed:2" kills, with SIGKILL, the scheduler's process
    group (FREEHANDS_TEST_KILL_PGID) and then this server's own group, which is the harness's,
    right after the 2nd successful mark_fixed. Nothing of the session survives the kill, so the
    crash lands at a known point instead of a lucky one."""
    wanted, _, nth = os.environ.get("FREEHANDS_TEST_KILL", "").partition(":")
    _calls[action] = _calls.get(action, 0) + 1
    if wanted == action and _calls[action] == int(nth or 1):
        if os.environ.get("FREEHANDS_TEST_KILL_PGID"):
            try:
                os.killpg(int(os.environ["FREEHANDS_TEST_KILL_PGID"]), signal.SIGKILL)
            except ProcessLookupError:
                pass
        os.killpg(os.getpgid(0), signal.SIGKILL)


def main() -> None:
    store = Store(os.environ["FREEHANDS_DB"])
    token = os.environ.get("FREEHANDS_TOKEN", "")
    row = store._one("SELECT role, purpose FROM sessions WHERE token = ?", token)
    allowed = callable_for(row["role"], row["purpose"]) if row else []
    listed = tools_for(row["role"], row["purpose"]) if row else []
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            reply = handle(store, token, allowed, msg, listed)
        except Exception as failure:  # the server keeps serving whatever one message did
            rid = msg.get("id") if isinstance(msg, dict) else None
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"{type(failure).__name__}: {failure}"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
