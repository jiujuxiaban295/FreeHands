"""A prototype tool surface for the v0.2 planner: get_requirement, create_plan, escalate. Stdio MCP,
the same wire format as freehands/mcp_server.py, but backed by files instead of the store:

    PLAN_REQ    JSON {"text": ..., "human_answers": [...]}       what get_requirement returns
    PLAN_OUT    where an accepted plan is written (JSON)
    PLAN_LOG    every call, accepted or refused, one JSON line each

create_plan applies the checks of design 5.6 with the ownership rule as revised after the spike
(case-folded, parents are directories, within one task too). All or nothing: a refused plan writes
nothing and the refusal says exactly what to change.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from graph import check_plan, overlaps_fixed  # noqa: E402

READ = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
STR = {"type": "string"}
TASK = {"type": "object", "additionalProperties": False,
        "required": ["name", "title", "spec", "files", "checks", "depends_on", "review_first"],
        "properties": {
            "name": {**STR, "description": "A short name for this part, used only to refer to it in depends_on."},
            "title": {**STR, "description": "What this part is, in the language of the requirement. The person "
                                            "sees it as the part's name in progress reports."},
            "spec": {**STR, "description": "Everything an implementer needs who sees only this part, the titles and "
                                           "specs of the parts it depends on, and the code they left in the "
                                           "repository. Spell out every interface other parts rely on: names, "
                                           "signatures, file formats."},
            "files": {"type": "array", "items": STR, "minItems": 1,
                      "description": "Repository paths this part owns; a path ending in `/` owns a directory. No two "
                                     "parts may own the same path, and only owned files are committed."},
            "checks": {"type": "array", "items": STR, "minItems": 2,
                       "description": "Acceptance checks, one observable behaviour each."},
            "depends_on": {"type": "array", "items": STR,
                           "description": "Names of parts whose code must be in the repository before this part "
                                          "starts. Empty if it can start at once."},
            "review_first": {"type": "boolean",
                             "description": "Review and fix this part before any part that depends on it starts. "
                                            "Use it for a foundation many parts build on; otherwise false: every "
                                            "part is reviewed together at the end."}}}
TOOLS = {
    "get_requirement": {"name": "get_requirement", "annotations": READ,
                        "description": "Read the requirement exactly as the person wrote it, and their answers to "
                                       "questions.",
                        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    "create_plan": {"name": "create_plan", "annotations": WRITE,
                    "description": "Create the whole plan in one call: the explanation for the person and every "
                                   "part. Parts with no dependency between them are developed at the same time, "
                                   "each in its own copy of the repository; when every part is in, one review of "
                                   "the whole covers all the checks. All or nothing: a refused plan creates "
                                   "nothing, and the refusal says what to change.",
                    "inputSchema": {"type": "object", "additionalProperties": False, "required": ["summary", "tasks"],
                                    "properties": {
                                        "summary": {**STR, "description": "The plan explained to the person, who "
                                                    "approves it from this text alone."},
                                        "tasks": {"type": "array", "minItems": 1, "items": TASK}}}},
    "escalate": {"name": "escalate", "annotations": WRITE,
                 "description": "Ask a person to decide, when the plan cannot be made without a decision that is not "
                                "yours. Plain words, in the language of the requirement.",
                 "inputSchema": {"type": "object", "additionalProperties": False, "required": ["question", "options"],
                                 "properties": {"question": STR, "options": {"type": "array", "items": STR}}}},
}


def validate(args: dict) -> list[str]:
    problems = []
    tasks = args.get("tasks") or []
    if not isinstance(tasks, list) or not tasks:
        return ["a plan needs at least one part"]
    if not str(args.get("summary", "")).strip():
        problems.append("write the summary for the person")
    names = [t.get("name") for t in tasks if isinstance(t, dict)]
    if len(set(names)) != len(names):
        problems.append("two parts share a name")
    plan = {}
    for t in tasks:
        if not isinstance(t, dict):
            return ["every part must be an object"]
        n = t.get("name") or "?"
        if not str(t.get("title", "")).strip() or not str(t.get("spec", "")).strip():
            problems.append(f"part {n} needs a title and a spec")
        files = [f.strip() for f in t.get("files") or [] if isinstance(f, str) and f.strip()]
        if not files:
            problems.append(f"part {n} must name the files it owns")
        bad = [f for f in files if f.startswith("/") or ".." in f.split("/") or f in (".", "./")]
        if bad:
            problems.append(f"part {n}: {bad} are not paths inside the repository")
        if len([c for c in t.get("checks") or [] if isinstance(c, str) and c.strip()]) < 2:
            problems.append(f"part {n} needs at least two acceptance checks")
        plan[n] = {"deps": list(t.get("depends_on") or []), "files": files}
    return problems + check_plan(plan, overlaps_fixed, within=True)


def log(entry: dict) -> None:
    with open(os.environ["PLAN_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def call(name: str, args: dict) -> tuple[str, bool]:
    if name == "get_requirement":
        with open(os.environ["PLAN_REQ"], encoding="utf-8") as f:
            req = json.load(f)
        log({"tool": name, "ok": True})
        reply = {"requirement": {"text": req["text"]}, "human_answers": req.get("human_answers", []),
                 "human_notes": [], "plans": []}
        if "references" in req:  # direction 5: what the researcher found (research.py, research_plan.py)
            reply["references"] = req["references"]
        return json.dumps(reply, ensure_ascii=False), False
    if name == "create_plan":
        if os.path.exists(os.environ["PLAN_OUT"]):
            log({"tool": name, "ok": False, "refused": "already planned"})
            return "Refused: the plan already exists.", True
        problems = validate(args)
        log({"tool": name, "ok": not problems, "refused": problems, "args": args})
        if problems:
            return "Refused: " + "; ".join(problems), True
        with open(os.environ["PLAN_OUT"], "w", encoding="utf-8") as f:
            json.dump(args, f, ensure_ascii=False, indent=2)
        return json.dumps({"parts": len(args["tasks"]), "status": "awaiting_approval",
                           "note": "A person reviews the plan before any work starts."}), False
    if name == "escalate":
        log({"tool": name, "ok": True, "args": args})
        with open(os.environ["PLAN_OUT"] + ".question", "w", encoding="utf-8") as f:
            json.dump(args, f, ensure_ascii=False, indent=2)
        return json.dumps({"asked": True, "note": "The work waits for the person's answer. End your session."}), False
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
