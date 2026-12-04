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
                               "(a turn of theirs in the conversation, a note, an answer, a check of source "
                               "`human`). At least 4 characters."}
CHECKS_FROM_PERSON = {
    "type": "array", "description": "Acceptance checks drawn from the person's own words: for each thing they asked "
                                    "for in so many words, above all what they added or corrected in the conversation. "
                                    "Each carries the words it comes from, copied exactly; such a check is theirs, and "
                                    "no agent can drop or change it later.",
    "items": {"type": "object", "additionalProperties": False, "required": ["text", "quote"],
              "properties": {"text": {**STR, "description": "The check: one observable behaviour."}, "quote": QUOTE}}}

TOOLS = {
    "get_requirement": tool(
        "get_requirement",
        "Read the requirement exactly as the person wrote it, every note they left, their answers to questions, "
        "every plan made so far, including voided ones (the person did not agree with them, and said why in the "
        "conversation), and last `conversation`: every turn the person and you said, verbatim and in order, the "
        "newest at the end, whether the person said to start, and whether the direction is settled. For "
        "the planner also: `notes` (what implementers and reviewers left for you, on every part, and how you "
        "ruled), `plan_changes` (what you changed in the plan after the person approved it), and on each part "
        "`changed_beyond_the_plan` (files it changed that the plan did not name for it), and `scan` once a reviewer "
        "scanned the code for you (how it ended; get_scan has the report). For a reviewer that scans the code before "
        "the plan, it returns only what the system hands it, exactly as stored: the requirement text, `conversation` "
        "(every turn of the person's and the planner's, word for word and in order), `planner_reading`, and its own "
        "earlier report if it scanned this requirement before.",
        annotations=READ),
    "get_conversation": tool(
        "get_conversation",
        "Read the conversation in pages, when it is too long to come back whole in get_requirement: the turns after "
        "number `after` (0 for the beginning), and `more_after`, the number to pass next, until it is null.",
        {"after": {"type": "integer", "description": "Return the turns after this number. 0 starts at the beginning."}},
        annotations=READ),
    "reply": tool(
        "reply",
        "Your turn in the conversation with the person, before the plan. `ask`: `text` is said to the person, in "
        "their language and in plain everyday words; put everything you need to ask into this one turn, and ask "
        "only what would change the plan. The work then waits for them, and your session ends. `settled`: the "
        "direction is settled (not every detail has to be); `reading` is what you understand they want, with "
        "every assumption you make where they left something open. It is kept as your reading of the requirement; "
        "a reviewer then scans the code with it and with the conversation, both handed over exactly as stored, and "
        "the plan comes after, in a session of its own. Once the person said to start "
        "(`conversation.person_said_start`), `ask` is refused: settle, and plan with what you have.",
        {"kind": {"type": "string", "enum": ["ask", "settled"]},
         "text": {**STR, "description": "For `ask`: what you say to the person. Markdown, no ids, no code unless it is "
                                        "the point. At most 6000 characters."},
         "reading": {**STR, "description": "For `settled`: your reading of the requirement, in your own words: what "
                                           "they want, what they said it must and must not do, and the assumptions "
                                           "you make. At most 6000 characters."},
         "rescan": {"type": "boolean",
                    "description": "For `settled`, when a scan report exists already (`scan` in get_requirement). "
                                   "True, the default: the reviewer scans the code again with your new reading. "
                                   "False: the report you have still covers everything the person said since, so it "
                                   "is kept and no scan is made. With no report to keep, the code is scanned either "
                                   "way."}},
        ("kind",)),
    "get_scan": tool(
        "get_scan",
        "Read the reviewer's scan of the code, made before the plan with the conversation and your reading: `status` "
        "(`done`; `skipped`, the repository has no files yet; `failed`, the scan did not come back, and "
        "`no_report_because` says why), which reading the report was made for, how many turns the person has said "
        "since that the reviewer was not handed (`person_turns_since_it_was_made`), and `report`, its four sections: "
        "`asked` (what the person asked, their words quoted), `code` (where the work lands: paths, names, "
        "signatures, what the code does today, the project's own checks, traps), `decide` (what in the code the "
        "person should still decide) and `departs` (where your reading departs from the person's words). A long "
        "report comes back as the sizes of its sections: read each with `section`.",
        {"section": {"type": "string", "enum": ["asked", "code", "decide", "departs"],
                     "description": "One section only. Leave out for the whole report."}},
        annotations=READ),
    "report_scan": tool(
        "report_scan",
        "Hand in your scan of the repository, once, in four sections, in the person's language. Facts with file "
        "paths, no plan. All or nothing: a refused report keeps nothing, and the refusal says what to change. Your "
        "session ends with this call.",
        {"asked": {**STR, "description": "What the person asked, from their words alone: every outcome, rule, "
                                         "boundary and exclusion, one short line each, numbered P1, P2, ..., each "
                                         "with their exact words quoted. At most 4000 characters."},
         "code": {**STR, "description": "Where the work lands and what it must follow: file path, the class, "
                                        "function, setting or test helper, its exact signature or shape, why it "
                                        "matters here; what the code does today where the requirement depends on it; "
                                        "the checks the project runs on these paths; what would make the most direct "
                                        "way of writing or testing this fail; other places that mention the feature. "
                                        "Only what you read; mark what you infer. If nothing in the repository bears "
                                        "on the requirement, say so in one line. At most 8000 characters."},
         "decide": {**STR, "description": "What in the code the person should still decide: only choices that change "
                                          "what they get, that the code forces or makes non-obvious, and that the "
                                          "conversation does not settle. For each: the question in plain words, the "
                                          "options, what the code does today, the option you would pick. Empty if "
                                          "there is none. At most 4000 characters."},
         "departs": {**STR, "description": "Where the planner's reading departs from the person's words, or is silent "
                                           "about something the code makes matter: quote the person, quote the "
                                           "reading, say how they differ. Empty if the reading matches. At most "
                                           "4000 characters."}},
        ("asked", "code")),
    "get_task": tool(
        "get_task",
        "Read your task: its spec, the files the plan names for it (a hint, not a limit), its acceptance checks, the "
        "person's requirement and answers, the latest change and every defect that is not closed; `notes`, what was "
        "left for the planner on this task and how the planner ruled (a ruling's `reason` is the planner speaking "
        "to you: follow it); when a merge conflicted, the conflicted files and what each side was doing. Call this "
        "first; it is the only source of what you should do.", annotations=READ),
    "create_task": tool(
        "create_task",
        "Create the one task for this requirement. `checks` are acceptance checks a reviewer will test one by one, "
        "so each must be a single observable behaviour. `files` are the repository paths this task is expected to "
        "change (a path ending in `/` is a directory): a hint, since every change is committed. A person reviews "
        "the plan before any work starts.",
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
        "nothing, and the refusal says what to change. Refused until you said the direction is settled (reply). A "
        "person reviews the plan before any work starts; if they do not agree they say so, this plan is voided, and "
        "you plan again.",
        {"summary": {**STR, "description": "The plan explained to the person, who approves it from this text "
                                           "alone: in the language of their requirement, short sentences, Markdown, "
                                           "no ids and no code. If they said to start before you had asked all you "
                                           "wanted, it states every assumption you made in their place."},
         "tasks": {"type": "array", "minItems": 1, "items": {
             "type": "object", "additionalProperties": False,
             "required": ["name", "title", "spec", "checks", "depends_on", "review_first"],
             "properties": {
                 "name": {**STR, "description": "A short name for this part, used only to refer to it in depends_on."},
                 "title": {**STR, "description": "What this part is, in the language of the requirement. The person "
                                                 "sees it as the part's name in progress reports."},
                 "spec": {**STR, "description": "Everything an implementer needs who sees only this part, the titles "
                                                "and specs of the parts it depends on, and the code they left in the "
                                                "repository. Spell out every interface other parts rely on: names, "
                                                "signatures, file formats."},
                 "files": {"type": "array", "items": STR,
                           "description": "Optional hint: the repository paths this part will mainly change (a path "
                                          "ending in `/` is a directory). It limits nothing: whatever the "
                                          "implementer changes is committed, and two parts may name the same path."},
                 "checks": {"type": "array", "items": STR,
                            "description": "Acceptance checks, one observable behaviour each. A part needs at least "
                                           "two, counting `checks_from_person`."},
                 "checks_from_person": CHECKS_FROM_PERSON,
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
        "Declare your work finished. The system commits everything you changed (but new caches, .log files and "
        "files over 1 MB) and sends it on; if you left the planner a note that asks for a ruling, the planner rules "
        "first. Refused while any defect is open, or has a note of yours the planner has not ruled on.",
        {"summary": {**STR, "description": "One sentence on what this change does."}}, ("summary",)),
    "mark_fixed": tool(
        "mark_fixed", "Mark one open defect as fixed, after you changed the code. The reviewer verifies it.",
        {"defect_id": STR, "note": {**STR, "description": "What you changed to fix it."}}, ("defect_id", "note")),
    "leave_note": tool(
        "leave_note",
        "Leave a note for the planner, who decides what you cannot and is the only one who asks the person. Use it "
        "whenever you meet something the plan did not foresee. `info`: you tell the planner something (you changed a "
        "file the plan did not name and why, an assumption you made); nothing stops. `ruling`: you ask the planner to "
        "decide (the spec and a check disagree, a check cannot be met, a problem no check covers); do first, by your "
        "best judgement, and the planner rules before anyone builds on your work. `person`: only the person can "
        "decide this; the planner decides whether to ask them. An implementer who finds a defect wrong or outside "
        "the task passes its `defect_id` (kind `ruling`) instead of fixing it.",
        {"kind": {"type": "string", "enum": ["info", "ruling", "person"]},
         "text": {**STR, "description": "What you met, and what you did or propose. The planner sees no more of your "
                                        "session than this. At most 1500 characters."},
         "defect_id": {**STR, "description": "Implementer only: the open defect this note says should not be fixed."}},
        ("kind", "text")),
    "report_defect": tool(
        "report_defect",
        "Record one defect in the change under review. It must cite the acceptance check it violates and name the "
        "file the problem is in, whichever file that is. A real problem no check covers is not a defect yet: leave "
        "the planner a note (leave_note, kind `ruling`); it can add a check, and you report the defect in the next "
        "review.",
        {"check_id": STR, "file": STR,
         "summary": {**STR, "description": "What is wrong and how to reproduce it, in one or two sentences."}},
        ("check_id", "file", "summary")),
    "verify_fix": tool(
        "verify_fix", "Say whether a defect marked fixed is really fixed in the change under review.",
        {"defect_id": STR, "passed": {"type": "boolean"},
         "note": {**STR, "description": "What you ran and what you saw."}}, ("defect_id", "passed", "note")),
    "finish_review": tool(
        "finish_review",
        "End the review. `approve` is refused while any defect is open; `request_changes` sends the open defects "
        "back to the implementer. If you left the planner a note that asks for a ruling, the planner rules before "
        "the task goes on.",
        {"verdict": {"type": "string", "enum": ["approve", "request_changes"]}}, ("verdict",)),
    "rule_note": tool(
        "rule_note",
        "Rule on one note left for you on this task (`notes` in get_task, those with status `open`). `let_through`: "
        "what the note says stands, and the task goes on. `refuse`: it does not; the task goes back to the "
        "implementer, who reads your `reason` as its instruction (this is not counted as a rework round). A note "
        "with a `defect_id` asks whether that defect should stand: `let_through` closes the defect, and needs "
        "`quote`; `refuse` keeps it, and the implementer must fix it. A reviewer's note sends nothing back: act on "
        "it with set_check if it is right, then rule either way. The task goes on once every open note is ruled. "
        "You cannot rule while a note says `must_ask_the_person_first`, nor refuse once `refusals_left` is 0: ask "
        "the person with escalate, and rule in the session that follows their answer.",
        {"note_id": STR, "verdict": {"type": "string", "enum": ["let_through", "refuse"]},
         "reason": {**STR, "description": "Why, and for a refusal what to do instead. The next session on the task "
                                          "reads it."},
         "quote": {**QUOTE, "description": QUOTE["description"] + " Needed when the ruling closes a defect. For a "
                                           "defect that comes from the person's own words, only words they said "
                                           "after it count."}},
        ("note_id", "verdict", "reason")),
    "dismiss_defect": tool(
        "dismiss_defect",
        "While the task waits for your ruling: close an open defect that goes beyond what the person asked for. "
        "Quote the person's words that show it. A defect that comes from the person's own words goes only by "
        "words they said after it.",
        {"defect_id": STR, "reason": STR, "quote": QUOTE}, ("defect_id", "reason", "quote")),
    "accept_as_is": tool(
        "accept_as_is",
        "Only when the person told you to take this task's work as it is (their answer to a question you asked "
        "while it waited for your ruling): close what the review left open, let the task's notes through, and "
        "accept the task. `quote` is exactly what they said. Without their word you cannot accept work: dismiss "
        "what goes beyond what they asked for, and the reviewer looks at it again.",
        {"reason": STR, "quote": {**STR, "description": "The person's words, said after the task stopped for your "
                                                        "ruling, copied exactly. At least 4 characters."}},
        ("reason", "quote")),
    "extend_rounds": tool(
        "extend_rounds",
        "Give this task two more rework rounds, at any time, with your reason. If it uses those up too, the person "
        "decides.", {"reason": STR}, ("reason",)),
    "set_check": tool(
        "set_check",
        "Change the acceptance checks of the plan, after the person approved it. `add` a check to `part` (give "
        "`quote` when it is drawn from the person's words); `change` the `text` of a check you wrote; `move` a check "
        "you wrote to `part`; `drop` a check you wrote; `replace` a check that comes from the person's own words "
        "(source `human`, or `from_person`) with `text`, which needs `quote`: the person's LATER words, copied "
        "exactly. You cannot change, move or drop a check that comes from the person's own words. A task already "
        "reviewed is reviewed again against the changed checks. Every change is kept, and your report tells the "
        "person of it.",
        {"op": {"type": "string", "enum": ["add", "change", "move", "drop", "replace"]},
         "reason": {**STR, "description": "Why. One sentence."},
         "check_id": {**STR, "description": "The check to change, move, drop or replace."},
         "part": {**STR, "description": "A task id as in `plans` of get_requirement: where to add or move the check."},
         "text": {**STR, "description": "The check: one observable behaviour, in the language of the requirement."},
         "quote": QUOTE},
        ("op", "reason")),
    "amend_plan": tool(
        "amend_plan",
        "Change the parts of the plan, after the person approved it, all or nothing. `add` new parts; `void` parts "
        "not yet started (or the part you are ruling on, when its merge conflict could not be resolved: void it and "
        "add a part that does its work after the other side is in); `depends` gives parts not yet started new "
        "dependencies. Work already merged is not taken back: a later part changes it. Once every part is in and "
        "the whole is under review, the plan is closed: add a check instead. Change only what the person's words "
        "cover; ask them first (escalate) before anything that goes beyond what they asked for. Every change is "
        "kept, and your report tells the person of it.",
        {"reason": {**STR, "description": "Why. One sentence."},
         "add": {"type": "array", "items": {
             "type": "object", "additionalProperties": False, "required": ["name", "title", "spec", "checks"],
             "properties": {
                 "name": {**STR, "description": "A short name, to refer to this new part in depends_on."},
                 "title": STR, "spec": STR,
                 "files": {"type": "array", "items": STR, "description": "Optional hint, as in create_plan."},
                 "checks": {"type": "array", "items": STR},
                 "checks_from_person": CHECKS_FROM_PERSON,
                 "depends_on": {"type": "array", "items": STR,
                                "description": "Task ids of existing parts, or names of parts added in this call."},
                 "review_first": {"type": "boolean"}}}},
         "void": {"type": "array", "items": STR, "description": "Task ids of the parts to void."},
         "depends": {"type": "array", "items": {
             "type": "object", "additionalProperties": False, "required": ["part", "depends_on"],
             "properties": {"part": {**STR, "description": "The task id of a part not yet started."},
                            "depends_on": {"type": "array", "items": STR}}}}},
        ("reason",)),
    "write_report": tool(
        "write_report", "Write the delivery report for the person. The requirement is then delivered; a planned "
        "one waits for the person to accept it or send it back.",
        {"text": STR,
         "plan_changes": {**STR, "description": "Needed when get_requirement shows `plan_changes` that are not yet "
                                                "`in_a_report`: what you changed in the plan after the person "
                                                "approved it and why, one short plain line per change, in their "
                                                "language, no ids. It is added below the report."}},
        ("text",)),
    "file_feedback": tool(
        "file_feedback",
        "Take in the person's send-back (`person_feedback` in get_requirement): file what they say is wrong as "
        "defects on the task that reviews the whole, which goes back to rework. Each defect cites a check: an "
        "active acceptance check, or `person` for the person's own words, which the system stores verbatim as a "
        "check of their own. Each quotes their words exactly.",
        {"defects": {"type": "array", "minItems": 1, "items": {
            "type": "object", "additionalProperties": False, "required": ["check_id", "file", "summary", "quote"],
            "properties": {
                "check_id": {**STR, "description": "An acceptance check's id, or `person` for the person's words."},
                "file": {**STR, "description": "The file the problem is in."},
                "summary": {**STR, "description": "What is wrong and how to see it, in one or two sentences."},
                "quote": {**STR, "description": "The person's words of this send-back this defect rests on, copied "
                                                "exactly. At least 4 characters."},
                "add_file": {"type": "boolean", "description": "Optional, and no longer needed: a defect may name "
                                                               "any file. True also adds the file to the files "
                                                               "the plan names."}}}}},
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
        "Change one part's spec, at any time after the person approved the plan: `old` is replaced by `new`. `old` "
        "must appear exactly once in the spec as it is now; there is no limit on how much you replace. Every "
        "revision is kept with what it replaced. Say why: `flags` when it answers an aligner's points, `reason` "
        "otherwise. A part already built is not sent back by this alone: refuse its note, or add a check.",
        {"part": {**STR, "description": "The part's task id, as in `plans` of get_requirement."},
         "old": {**STR, "description": "The exact text to replace, copied from the spec."},
         "new": {**STR, "description": "What replaces it."},
         "flags": {"type": "array", "items": STR, "description": "The points (ids like F-1) this revision answers."},
         "reason": {**STR, "description": "Why, in one sentence, when it answers no aligner's point."}},
        ("part", "old", "new")),
    "answer_flag": tool(
        "answer_flag",
        "Answer one point the aligner raised: `adopt` true once you revised the spec for it, false to keep the spec "
        "as it is. Say in one sentence what you changed or why you keep it.",
        {"flag_id": STR, "adopt": {"type": "boolean"}, "note": STR}, ("flag_id", "adopt", "note")),
    "request_research": tool(
        "request_research",
        "Only when get_requirement shows `research` (the person asked to look for existing projects first), and only "
        "once the direction is settled: a researcher searches the web for open-source projects and libraries to "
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
        "Ask the person to decide, once they approved the plan and the work is under way (before that, you talk "
        "with them through reply). Only you, the planner, can. Use it only when the work cannot go on without a "
        "decision that is not yours: something their words do not settle, or a change that goes beyond what they "
        "asked for. The work it is about stops until they answer. Write the question and the options for someone "
        "who has not seen the code: in the language of their requirement, plain words, no ids like T-1 or C-3, no "
        "code unless it is the point. The options are words for the person to read: none of them does anything "
        "by itself. Their answer (the option they picked, and what they wrote) comes back to you in a new session, "
        "and you carry it out with your own tools. Do not offer stopping the requirement as an option: the system "
        "always adds it.",
        {"question": STR, "options": {"type": "array", "items": STR, "minItems": 2}}, ("question", "options")),
}

BY_PURPOSE = {
    # v0.12, stage 3 (design 5.13): before the plan the planner talks with the person, a turn per session; once
    # the direction is settled it plans. Asking is `reply` here: `escalate` is for the work after approval.
    ("planner", "converse"): ["get_requirement", "get_conversation", "get_scan", "reply"],
    # v0.12, stage 4 (design 5.14): between the two, a reviewer scans the code; the plan session reads its report.
    ("reviewer", "scan"): ["get_requirement", "report_scan"],
    ("planner", "plan"): ["get_requirement", "get_conversation", "get_scan", "create_plan", "reply",
                          "request_research"],
    ("researcher", "research"): ["get_requirement", "add_reference", "finish_research"],
    # v0.12 (design 5.12): the planner rules on a task's notes, and may change what it planned while it does.
    ("planner", "ruling"): ["get_requirement", "get_task", "rule_note", "dismiss_defect", "extend_rounds",
                            "revise_spec", "set_check", "amend_plan", "accept_as_is", "escalate"],
    ("planner", "report"): ["get_requirement", "get_task", "write_report", "escalate"],
    ("planner", "intake"): ["get_requirement", "get_task", "file_feedback", "void_check", "propose_new_requirement",
                            "accept_for_person", "escalate"],
    # Nobody but the planner asks the person: the others leave the planner a note.
    ("implementer", "resolve"): ["get_task", "submit_change", "leave_note"],
    ("reviewer", "align"): ["get_requirement", "flag_issue", "finish_alignment"],
    ("planner", "settle"): ["get_requirement", "revise_spec", "answer_flag"],
    ("implementer", "implement"): ["get_task", "submit_change", "mark_fixed", "leave_note"],
    ("reviewer", "review"): ["get_task", "report_defect", "verify_fix", "finish_review", "leave_note"],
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
