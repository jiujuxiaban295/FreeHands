"""A prototype tool surface for the v0.2 researcher (direction 5): get_requirement, add_reference, finish.
Stdio MCP, the same wire format as freehands/mcp_server.py, backed by files instead of the store:

    RESEARCH_REQ   JSON {"text": ..., "human_answers": [...]}     what get_requirement returns
    RESEARCH_OUT   where the references and the closing note are written (JSON), on finish
    RESEARCH_LOG   every call, accepted or refused, one JSON line each

The checks are the ones the store would make: at most MAX_REFS references, https links only, a fixed
set of ways to borrow, a length limit on every field (web pages are untrusted, and whatever the
researcher writes flows on to the planner), nothing accepted after finish.
"""

from __future__ import annotations

import json
import os
import sys

MAX_REFS = 5
LIMITS = {"url": 300, "name": 100, "what": 300, "detail": 800, "license": 60, "last_activity": 60, "note": 400}
BORROW = ["library", "structure", "edge_cases"]

READ = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
STR = {"type": "string"}
TOOLS = {
    "get_requirement": {"name": "get_requirement", "annotations": READ,
                        "description": "Read the requirement exactly as the person wrote it, and their answers to "
                                       "questions.",
                        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    "add_reference": {
        "name": "add_reference", "annotations": WRITE,
        "description": f"Record one existing project or library the planner could borrow from. At most {MAX_REFS}. "
                       "Only cite a page you opened in this session.",
        "inputSchema": {"type": "object", "additionalProperties": False,
                        "required": ["url", "name", "what", "borrow", "detail", "license", "last_activity"],
                        "properties": {
                            "url": {**STR, "description": "The page you opened: the repository or the package page."},
                            "name": {**STR, "description": "The project's or library's name."},
                            "what": {**STR, "description": "One sentence: what it is."},
                            "borrow": {"type": "string", "enum": BORROW,
                                       "description": "library: use it as a dependency; structure: follow how it is "
                                                      "built; edge_cases: learn from the cases it handles."},
                            "detail": {**STR, "description": "Exactly what to take from it. For edge_cases, list "
                                                             "the cases."},
                            "license": {**STR, "description": "The license as the page states it, or `unknown`."},
                            "last_activity": {**STR, "description": "The latest commit or release date the page "
                                                                    "shows, or `unknown`."}}}},
    "finish": {"name": "finish", "annotations": WRITE,
               "description": "End the research. With no references, say in the note why nothing fits.",
               "inputSchema": {"type": "object", "additionalProperties": False, "required": ["note"],
                               "properties": {"note": {**STR, "description": "One or two sentences for the planner."}}}},
}

_refs: list[dict] = []


def log(entry: dict) -> None:
    with open(os.environ["RESEARCH_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def too_long(args: dict) -> list[str]:
    return [f"`{k}` is longer than {n} characters" for k, n in LIMITS.items()
            if isinstance(args.get(k), str) and len(args[k]) > n]


def call(name: str, args: dict) -> tuple[str, bool]:
    done = os.path.exists(os.environ["RESEARCH_OUT"])
    if name == "get_requirement":
        with open(os.environ["RESEARCH_REQ"], encoding="utf-8") as f:
            req = json.load(f)
        log({"tool": name, "ok": True})
        return json.dumps({"requirement": {"text": req["text"]}, "human_answers": req.get("human_answers", [])},
                          ensure_ascii=False), False
    if name in ("add_reference", "finish") and done:
        log({"tool": name, "ok": False, "refused": "already finished", "args": args})
        return "Refused: the research is already finished. End your session.", True
    if name == "add_reference":
        problems = too_long(args)
        if not str(args.get("url", "")).startswith("https://"):
            problems.append("`url` must be an https link to the page you opened")
        if args.get("borrow") not in BORROW:
            problems.append(f"`borrow` must be one of {', '.join(BORROW)}")
        if len(_refs) >= MAX_REFS:
            problems.append(f"at most {MAX_REFS} references; call finish")
        if any(r["url"] == args.get("url") for r in _refs):
            problems.append("this link is already recorded")
        if problems:
            log({"tool": name, "ok": False, "refused": problems, "args": args})
            return "Refused: " + "; ".join(problems), True
        _refs.append({k: args.get(k) for k in TOOLS[name]["inputSchema"]["properties"]})
        log({"tool": name, "ok": True, "args": args})
        return json.dumps({"recorded": len(_refs), "left": MAX_REFS - len(_refs)}), False
    if name == "finish":
        problems = too_long(args)
        if problems:
            log({"tool": name, "ok": False, "refused": problems, "args": args})
            return "Refused: " + "; ".join(problems), True
        with open(os.environ["RESEARCH_OUT"], "w", encoding="utf-8") as f:
            json.dump({"references": _refs, "note": args.get("note", "")}, f, ensure_ascii=False, indent=1)
        log({"tool": name, "ok": True, "args": args})
        return json.dumps({"finished": True, "references": len(_refs), "note": "End your session."}), False
    return f"`{name}` is not available in this session.", True


def main() -> None:
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or msg.get("id") is None:
            continue
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}},
                      "serverInfo": {"name": "onto", "version": "0.2-spike"}}
        elif method == "tools/list":
            result = {"tools": list(TOOLS.values())}
        elif method == "tools/call":
            body, error = call(params.get("name"), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": body}], "isError": error}
        elif method == "ping":
            result = {}
        else:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"no method {method}"}}
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
