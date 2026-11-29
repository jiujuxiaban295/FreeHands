"""Minimal stdio MCP server for harness smoke tests. Standard library only.

Two tools stand in for the ontology layer:
  get_task       read-only; returns a token the model cannot guess, proving the call happened
  report_defect  a write; appends to a log file, proving a side effect happened

Every request is appended to ONTO_LOG so a test can check what the harness actually sent.
"""
import json
import os
import sys
import time

LOG = os.environ.get("ONTO_LOG", "/tmp/onto-server.log")
WHO = os.environ.get("ONTO_CLIENT", "unknown")

TOOLS = [
    {
        "name": "get_task",
        "description": "Return the task assigned to the calling agent, including its verification token.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "report_defect",
        "description": "Record a defect against a file. Returns the new defect id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "Path of the file the defect is in."},
                "summary": {"type": "string", "description": "One sentence describing the defect."},
            },
            "required": ["file", "summary"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
]


if os.environ.get("ONTO_NO_ANNOTATIONS"):  # to see how a harness treats tools with no safety hints
    for _tool in TOOLS:
        _tool.pop("annotations", None)


def log(entry):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": round(time.time(), 2), "client": WHO, **entry}, ensure_ascii=False) + "\n")


def text(value):
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}


def handle(method, params):
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "onto", "version": "0.0.1"},
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name == "get_task":
            return text({"task_id": "T-7", "title": "Fix off-by-one in pager", "token": "KIWI-4821"})
        if name == "report_defect":
            return text({"defect_id": "D-1", "file": args.get("file"), "status": "open"})
        return {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
    if method == "ping":
        return {}
    return None


def main():
    log({"event": "start", "pid": os.getpid()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        method, rid = msg.get("method"), msg.get("id")
        log({"event": "request", "method": method, "params": msg.get("params")})
        if rid is None:  # a notification: no reply
            continue
        result = handle(method, msg.get("params") or {})
        if result is None:
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"no method {method}"}}
        else:
            reply = {"jsonrpc": "2.0", "id": rid, "result": result}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
    log({"event": "stop"})


if __name__ == "__main__":
    main()
