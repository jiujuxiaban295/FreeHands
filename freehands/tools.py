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
    "create_plan": tool(
        "create_plan",
        "Create the whole plan in one call: the explanation for the person and every part. Parts with no "
        "dependency between them are developed at the same time, each in its own copy of the repository; when "
        "every part is in, one review of the whole covers all the checks. All or nothing: a refused plan creates "
        "nothing, and the refusal says what to change. A person reviews the plan before any work starts.",
        {"summary": {**STR, "description": "The plan explained to the person, who approves it from this text "
                                           "alone: in the language of their requirement, short sentences, Markdown, "
                                           "no ids and no code."},
         "tasks": {"type": "array", "minItems": 1, "items": {
             "type": "object", "additionalProperties": False,
             "required": ["name", "title", "spec", "files", "checks", "depends_on", "review_first"],
             "properties": {
                 "name": {**STR, "description": "A short name for this part, used only to refer to it in depends_on."},
                 "title": {**STR, "description": "What this part is, in the language of the requirement. The person "
                                                 "sees it as the part's name in progress reports."},
                 "spec": {**STR, "description": "Everything an implementer needs who sees only this part, the titles "
                                                "and specs of the parts it depends on, and the code they left in the "
                                                "repository. Spell out every interface other parts rely on: names, "
                                                "signatures, file formats."},
                 "files": {"type": "array", "items": STR, "minItems": 1,
                           "description": "Repository paths this part owns; a path ending in `/` owns a directory. No "
                                          "two parts may own the same path, and only owned files are committed."},
                 "checks": {"type": "array", "items": STR, "minItems": 2,
                            "description": "Acceptance checks, one observable behaviour each."},
                 "depends_on": {"type": "array", "items": STR,
                                "description": "Names of parts whose code must be in the repository before this part "
                                               "starts. Empty if it can start at once."},
                 "review_first": {"type": "boolean",
                                  "description": "Review and fix this part before any part that depends on it starts. "
                                                 "Use it for a foundation many parts build on; otherwise false: every "
                                                 "part is reviewed together at the end."}}}}},
        ("summary", "tasks")),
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
        "write_report", "Write the delivery report for the person. The requirement is then delivered; a planned "
        "one waits for the person to accept it or send it back.",
        {"text": STR}, ("text",)),
    "file_feedback": tool(
        "file_feedback",
        "Take in the person's send-back (`person_feedback` in get_requirement): file what they say is wrong as "
        "defects on the task that reviews the whole, which goes back to rework. Each defect cites a check: an "
        "active acceptance check, or `person` for the person's own words, which the system stores verbatim as a "
        "check of their own. Each quotes their words exactly. You cannot write checks.",
        {"defects": {"type": "array", "minItems": 1, "items": {
            "type": "object", "additionalProperties": False, "required": ["check_id", "file", "summary", "quote"],
            "properties": {
                "check_id": {**STR, "description": "An acceptance check's id, or `person` for the person's words."},
                "file": {**STR, "description": "The file the problem is in."},
                "summary": {**STR, "description": "What is wrong and how to see it, in one or two sentences."},
                "quote": {**STR, "description": "The person's words of this send-back this defect rests on, copied "
                                                "exactly. At least 4 characters."},
                "add_file": {"type": "boolean", "description": "True when the file is not one of the requirement's "
                                                               "and the person's words are about it (a README, say): "
                                                               "it is added to the files of the work."}}}}},
        ("defects",)),
    "accept_for_person": tool(
        "accept_for_person",
        "Only when the person's words are a reply to the delivery (`reply_to_delivery` in `person_feedback`) and "
        "they accept it as it is (they are satisfied, say it can be merged or closed, thank you): end the "
        "requirement as accepted, quoting their words exactly. If they also ask for any change, do not call this: "
        "file what they want changed instead.",
        {"quote": {**STR, "description": "The person's words that accept the delivery, copied exactly. At least 4 "
                                         "characters."}},
        ("quote",)),
    "propose_new_requirement": tool(
        "propose_new_requirement",
        "Say that the person's send-back asks for something new rather than pointing at what the delivery got "
        "wrong. You do not decide it: the person is asked whether to rework it here or make it a new requirement.",
        {"reason": {**STR, "description": "One sentence, for the person: why this looks like something new."}},
        ("reason",)),
    "flag_issue": tool(
        "flag_issue",
        "Record one point about one part of the plan, before any code is written: a `conflict` (the spec prescribes "
        "something that breaks an acceptance check, the person's words, or a real user's situation) or an "
        "`ambiguity` (a check or the spec can be read two ways that lead to different code). It is an opinion: the "
        "planner decides what to do with it.",
        {"part": {**STR, "description": "The part's task id, as in `plans` of get_requirement."},
         "kind": {"type": "string", "enum": ["conflict", "ambiguity"]},
         "text": {**STR, "description": "What is wrong and what a user would see, in one or two sentences."},
         "quote": {**STR, "description": "Words of that part's spec this point is about, copied exactly (required for a "
                                         "conflict). At least 4 characters."},
         "check_id": {**STR, "description": "The acceptance check it conflicts with, if one."}},
        ("part", "kind", "text")),
    "finish_alignment": tool(
        "finish_alignment", "End the check of the plan, once every point is recorded (or there is none).",
        annotations=WRITE),
    "revise_spec": tool(
        "revise_spec",
        "Change the sentences at fault in one part's spec: `old` is replaced by `new`. `old` must appear exactly once "
        "in the spec, and at most 600 characters and a third of the spec are replaced at once. Every revision is "
        "kept. You cannot change acceptance checks.",
        {"part": STR, "old": {**STR, "description": "The exact text to replace, copied from the spec."},
         "new": {**STR, "description": "What replaces it."},
         "flags": {"type": "array", "items": STR, "description": "The points (ids like F-1) this revision answers."}},
        ("part", "old", "new")),
    "answer_flag": tool(
        "answer_flag",
        "Answer one point the aligner raised: `adopt` true once you revised the spec for it, false to keep the spec "
        "as it is. Say in one sentence what you changed or why you keep it.",
        {"flag_id": STR, "adopt": {"type": "boolean"}, "note": STR}, ("flag_id", "adopt", "note")),
    "request_research": tool(
        "request_research",
        "Only when get_requirement shows `research` (the person asked to look for existing projects first), and only "
        "once you have no more questions: a researcher searches the web for open-source projects and libraries to "
        "borrow from, and you plan once it is done. Your session ends with this call.",
        {"focus": {**STR, "description": "One sentence for the researcher, in the language of the requirement: what "
                                         "the person settled in their answers and what is worth looking for. At most "
                                         "300 characters."}}),
    "add_reference": tool(
        "add_reference",
        "Record one existing project or library the planner could borrow from, from a page you opened in this session. "
        "At most 5. `code` (copy its code, keeping its licence notice) and `library` (add it as a dependency) are "
        "accepted only under a permissive licence: MIT, BSD, Apache-2.0, ISC and the like.",
        {"url": {**STR, "description": "The page you opened: the repository or the package page (https)."},
         "name": {**STR, "description": "The project's or library's name."},
         "what": {**STR, "description": "One sentence: what it is."},
         "borrow": {"type": "string", "enum": ["code", "library", "structure", "edge_cases"],
                    "description": "code: copy named files or functions; library: use it as a dependency; structure: "
                                   "follow how it is built; edge_cases: learn from the cases it handles."},
         "detail": {**STR, "description": "Exactly what to take from it: the files or functions for `code`, the cases "
                                          "for `edge_cases`."},
         "license": {**STR, "description": "The licence as the page states it, or `unknown`."},
         "last_activity": {**STR, "description": "The latest commit or release date the page shows, or `unknown`."},
         "stars": {"type": "integer", "description": "The star count the page shows, if it shows one."}},
        ("url", "name", "what", "borrow", "detail", "license", "last_activity")),
    "finish_research": tool(
        "finish_research",
        "End the research. With no references, say in `note` why nothing fits.",
        {"note": {**STR, "description": "One or two sentences for the planner. At most 400 characters."}}, ("note",)),
    "void_check": tool(
        "void_check",
        "While taking in a send-back: drop an acceptance check the person's words now contradict (they say the long "
        "break should be 20 minutes; a check says 15). Quote their words exactly. Then file the defects, citing "
        "`person`.", {"check_id": STR, "quote": QUOTE}, ("check_id", "quote")),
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
    ("planner", "plan"): ["get_requirement", "create_plan", "escalate", "request_research"],
    ("researcher", "research"): ["get_requirement", "add_reference", "finish_research"],
    ("planner", "ruling"): ["get_requirement", "get_task", "rule_dispute", "dismiss_defect", "extend_rounds",
                            "escalate"],
    ("planner", "report"): ["get_requirement", "get_task", "write_report", "escalate"],
    ("planner", "intake"): ["get_requirement", "get_task", "file_feedback", "void_check", "propose_new_requirement",
                            "accept_for_person", "escalate"],
    ("implementer", "resolve"): ["get_task", "submit_change", "escalate"],
    ("reviewer", "align"): ["get_requirement", "flag_issue", "finish_alignment"],
    ("planner", "settle"): ["get_requirement", "revise_spec", "answer_flag"],
    ("implementer", "implement"): ["get_task", "submit_change", "mark_fixed", "dispute_defect", "escalate"],
    ("reviewer", "review"): ["get_task", "report_defect", "verify_fix", "finish_review", "escalate"],
}


# Accepted but never listed: v0.1's single-task create_task, kept for homes made before plans and for the
# fake harness's v0.1 scenarios. A model is shown create_plan only.
UNLISTED = {("planner", "plan"): ["create_task"]}


def tools_for(role: str, purpose: str) -> list[str]:
    """What a session is shown (tools/list)."""
    return BY_PURPOSE.get((role, purpose), [])


def callable_for(role: str, purpose: str) -> list[str]:
    """What a session may call: what it is shown, and the unlisted v0.1 tools."""
    return tools_for(role, purpose) + UNLISTED.get((role, purpose), [])
