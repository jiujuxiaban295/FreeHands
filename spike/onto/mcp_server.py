"""Stdio MCP server that exposes the ontology store's actions as tools. Standard library only.

One server process serves one agent. Who it is comes from the environment, set by the
scheduler when it starts the harness, never from the model:

    ONTO_DB     path of the SQLite store
    ONTO_AGENT  the agent's id, e.g. dsh
    ONTO_ROLE   planner | implementer | reviewer
    ONTO_TASK   the task this session is bound to (not set for the planner)

The tool list is cut down to the role's own actions, and the store checks the role again on
every call. A refusal comes back as an MCP error result whose text tells the agent what to do.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from onto.store import RuleError, Store  # noqa: E402

AGENT = os.environ.get("ONTO_AGENT", "unknown")
ROLE = os.environ.get("ONTO_ROLE", "")
TASK = os.environ.get("ONTO_TASK", "")

READ = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}


def tool(name, description, properties=None, required=(), annotations=WRITE):
    return {"name": name, "description": description, "annotations": annotations,
            "inputSchema": {"type": "object", "properties": properties or {}, "required": list(required),
                            "additionalProperties": False}}


STR = {"type": "string"}
TOOLS = {
    "get_task": tool(
        "get_task",
        "Read your task: its spec, the files it owns, its acceptance checks, the latest change and every "
        "defect that is not closed. Call this first; it is the only source of what you should do.",
        annotations=READ),
    "create_task": tool(
        "create_task",
        "Create one task for an implementer. `checks` are acceptance checks a reviewer will test one by one, "
        "so each must be a single observable behaviour. `files` are the paths this task owns.",
        {"title": STR, "spec": STR, "files": {"type": "array", "items": STR},
         "checks": {"type": "array", "items": STR, "minItems": 2}},
        ("title", "spec", "files", "checks")),
    "submit_change": tool(
        "submit_change",
        "Declare your work finished. The system commits your files and sends them to review. Refused while "
        "any defect is still open.",
        {"summary": {**STR, "description": "One sentence on what this change does."}}, ("summary",)),
    "mark_fixed": tool(
        "mark_fixed", "Mark one open defect as fixed, after you changed the code. The reviewer verifies it.",
        {"defect_id": STR, "note": {**STR, "description": "What you changed to fix it."}}, ("defect_id", "note")),
    "report_defect": tool(
        "report_defect",
        "Record one defect in the change under review. It must cite the acceptance check it violates and a "
        "file the task owns.",
        {"check_id": STR, "file": STR,
         "summary": {**STR, "description": "What is wrong and how to reproduce it, in one or two sentences."}},
        ("check_id", "file", "summary")),
    "verify_fix": tool(
        "verify_fix", "Say whether a defect marked fixed is really fixed in the change under review.",
        {"defect_id": STR, "passed": {"type": "boolean"},
         "note": {**STR, "description": "What you ran and what you saw."}}, ("defect_id", "passed", "note")),
    "finish_review": tool(
        "finish_review",
        "End the review. `approve` is refused while any defect is open; `request_changes` sends the open "
        "defects back to the implementer.",
        {"verdict": {"type": "string", "enum": ["approve", "request_changes"]}}, ("verdict",)),
    "escalate": tool(
        "escalate",
        "Ask a human to decide. Use it only when the task cannot go on without a decision that is not yours.",
        {"question": STR, "options": {"type": "array", "items": STR, "minItems": 2}}, ("question", "options")),
}

BY_ROLE = {
    "planner": ["create_task", "get_task"],
    "implementer": ["get_task", "submit_change", "mark_fixed", "escalate"],
    "reviewer": ["get_task", "report_defect", "verify_fix", "finish_review", "escalate"],
}


def call(store: Store, name: str, args: dict) -> dict:
    if name not in BY_ROLE.get(ROLE, ()):
        return {"content": [{"type": "text", "text": f"`{name}` is not available to role `{ROLE}`."}], "isError": True}
    if name != "create_task":
        args = {**args, "task_id": TASK}
    try:
        result = store.act(AGENT, ROLE, name, **args)
    except RuleError as refusal:
        return {"content": [{"type": "text", "text": f"Refused: {refusal}"}], "isError": True}
    except TypeError as bad_args:
        return {"content": [{"type": "text", "text": f"Bad arguments: {bad_args}"}], "isError": True}
    _test_kill(name)
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False}


_calls: dict[str, int] = {}


def _test_kill(action: str) -> None:
    """Test hook: ONTO_TEST_KILL="mark_fixed:2" kills the scheduler's whole process group with SIGKILL
    right after the 2nd successful mark_fixed, so a crash lands at a known point instead of a lucky one."""
    wanted, _, nth = os.environ.get("ONTO_TEST_KILL", "").partition(":")
    _calls[action] = _calls.get(action, 0) + 1
    if wanted == action and _calls[action] == int(nth or 1):
        import signal
        os.killpg(int(os.environ["ONTO_TEST_KILL_PGID"]), signal.SIGKILL)


def main() -> None:
    store = Store(os.environ["ONTO_DB"])
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if rid is None:
            continue  # a notification
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "onto", "version": "0.0.1"}}
        elif method == "tools/list":
            result = {"tools": [TOOLS[name] for name in BY_ROLE.get(ROLE, ())]}
        elif method == "tools/call":
            result = call(store, params.get("name"), params.get("arguments") or {})
        elif method == "ping":
            result = {}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid,
                                         "error": {"code": -32601, "message": f"no method {method}"}}) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
