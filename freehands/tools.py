"""The tool surface: which store actions each kind of session sees, described for a model.

The list is cut down by role and purpose so a model is never shown an action it may not take;
the store checks the role again on every call regardless.
"""

from __future__ import annotations

READ = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
STR = {"type": "string"}


def tool(name: str, description: str, properties: dict | None = None, required=(), annotations=WRITE) -> dict:
    # Codex refuses MCP tools without safety annotations when its approval policy is `never`.
    return {"name": name, "description": description, "annotations": annotations,
            "inputSchema": {"type": "object", "properties": properties or {}, "required": list(required),
                            "additionalProperties": False}}


QUOTE = {**STR, "description": "Words copied exactly from the requirement or from something a person wrote "
                               "(a note, an answer, a check of source `human`). At least 4 characters."}

TOOLS = {
    "get_requirement": tool(
        "get_requirement",
        "Read the requirement exactly as the person wrote it, every note they left (for example why an earlier "
        "plan was sent back), their answers to questions, and every plan made so far, including voided ones.",
        annotations=READ),
    "get_task": tool(
        "get_task",
        "Read your task: its spec, the files it owns, its acceptance checks, the person's requirement and answers, "
        "the latest change and every defect that is not closed. Call this first; it is the only source of what "
        "you should do.", annotations=READ),
    "create_task": tool(
        "create_task",
        "Create the one task for this requirement. `checks` are acceptance checks a reviewer will test one by one, "
        "so each must be a single observable behaviour. `files` are the repository paths this task owns (a path "
        "ending in `/` owns a directory). A person reviews the plan before any work starts.",
        {"title": STR, "spec": STR, "files": {"type": "array", "items": STR, "minItems": 1},
         "checks": {"type": "array", "items": STR, "minItems": 2},
         "summary": {**STR, "description": "The plan explained to the person, who approves it from this text, not "
                                           "from the spec: in the language of their requirement, short sentences, "
                                           "Markdown, no ids, no code. What will be built; the decisions you made "
                                           "that they did not state; anything that goes beyond what they asked for, "
                                           "so they can strike it out."}},
        ("title", "spec", "files", "checks", "summary")),
    "submit_change": tool(
        "submit_change",
        "Declare your work finished. The system commits the task's files and sends them to review. Refused while "
        "any defect is open or disputed.",
        {"summary": {**STR, "description": "One sentence on what this change does."}}, ("summary",)),
    "mark_fixed": tool(
        "mark_fixed", "Mark one open defect as fixed, after you changed the code. The reviewer verifies it.",
        {"defect_id": STR, "note": {**STR, "description": "What you changed to fix it."}}, ("defect_id", "note")),
    "dispute_defect": tool(
        "dispute_defect",
        "Say that an open defect is wrong or outside the task, instead of fixing it. The planner rules on it; "
        "you cannot submit until it has. Each defect may be disputed once.",
        {"defect_id": STR, "reason": {**STR, "description": "Why the defect should not be fixed."}},
        ("defect_id", "reason")),
    "report_defect": tool(
        "report_defect",
        "Record one defect in the change under review. It must cite the acceptance check it violates and a file "
        "the task owns. A problem no check covers is not a defect: use escalate.",
        {"check_id": STR, "file": STR,
         "summary": {**STR, "description": "What is wrong and how to reproduce it, in one or two sentences."}},
        ("check_id", "file", "summary")),
    "verify_fix": tool(
        "verify_fix", "Say whether a defect marked fixed is really fixed in the change under review.",
        {"defect_id": STR, "passed": {"type": "boolean"},
         "note": {**STR, "description": "What you ran and what you saw."}}, ("defect_id", "passed", "note")),
    "finish_review": tool(
        "finish_review",
        "End the review. `approve` is refused while any defect is open or disputed; `request_changes` sends the "
        "open defects back to the implementer.",
        {"verdict": {"type": "string", "enum": ["approve", "request_changes"]}}, ("verdict",)),
    "rule_dispute": tool(
        "rule_dispute",
        "Rule on a disputed defect. `uphold` sends it back to the implementer to fix; `dismiss` closes it. Either "
        "way, quote the person's words your ruling rests on.",
        {"defect_id": STR, "verdict": {"type": "string", "enum": ["uphold", "dismiss"]},
         "reason": STR, "quote": QUOTE}, ("defect_id", "verdict", "reason", "quote")),
    "dismiss_defect": tool(
        "dismiss_defect",
        "While the task waits for a ruling on its rounds: close an open defect that goes beyond what the person "
        "asked for. Quote the person's words that show it.",
        {"defect_id": STR, "reason": STR, "quote": QUOTE}, ("defect_id", "reason", "quote")),
    "extend_rounds": tool(
        "extend_rounds",
        "While the task waits for a ruling on its rounds: let it go on for two more rework rounds. If it exceeds "
        "the new limit, a person decides.", {"reason": STR}, ("reason",)),
    "write_report": tool(
        "write_report", "Write the delivery report for the person. The requirement is then delivered.",
        {"text": STR}, ("text",)),
    "escalate": tool(
        "escalate",
        "Ask a person to decide. Use it only when the work cannot go on without a decision that is not yours. The "
        "work stops until they answer. Write the question and the options for someone who has not seen the code: "
        "in the language of their requirement, plain words, no ids like T-1 or C-3, no code unless it is the point. Do not offer stopping the requirement as an option: the system always adds it. "
        "When the planner hands a round ruling to a person, the system also adds 'two more rounds' and 'accept as "
        "is', so offer only other options (or none).",
        {"question": STR, "options": {"type": "array", "items": STR}}, ("question", "options")),
}

BY_PURPOSE = {
    ("planner", "plan"): ["get_requirement", "create_task", "escalate"],
    ("planner", "ruling"): ["get_requirement", "get_task", "rule_dispute", "dismiss_defect", "extend_rounds",
                            "escalate"],
    ("planner", "report"): ["get_requirement", "get_task", "write_report", "escalate"],
    ("implementer", "implement"): ["get_task", "submit_change", "mark_fixed", "dispute_defect", "escalate"],
    ("reviewer", "review"): ["get_task", "report_defect", "verify_fix", "finish_review", "escalate"],
}


def tools_for(role: str, purpose: str) -> list[str]:
    return BY_PURPOSE.get((role, purpose), [])
