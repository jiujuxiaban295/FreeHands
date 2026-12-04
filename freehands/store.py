"""The ontology store: typed objects, the links between them, and actions guarded by rules.

Objects    requirement, note (a person's words on a requirement), task, check, change, defect,
           decision (a question for a person). Two more tables are not domain objects:
           `sessions` (one row per harness session, keyed by its token) and `events` (every
           attempted action, allowed or refused).

One door   every write goes through `act()` (the scheduler and the person, who are trusted to say
           who they are) or `act_session()` (an agent, whose identity comes only from the token
           the scheduler issued it). Both check the role and the objects' states inside one
           SQLite transaction, then record the attempt in `events` whether or not it was allowed.

Agents never message each other. An agent reads its objects, writes objects, and the scheduler
decides what runs next from the stored state alone, so any process may die at any moment and
a new one carries on.

Task lifecycle:
    todo -> in_progress -> in_review -> accepted -> merged
                 ^             |
                 +-- rework <--+      any state -> escalated: a question of the system's own waits for a person.
    todo -> void (the person spoke instead of approving)   escalated -> aborted, or back to where it was.
    in_progress | rework | in_review, or on its way to developed | in_review | accepted | rework
        -> noted: notes wait for the planner's ruling -> where it was going, or back to rework.

Notes to the planner (v0.12, stages 1 and 2, design 5.12): the planner is the highest authority among the agents,
and the only one that asks the person. An implementer or a reviewer that meets a surprise leaves a note (`memos`):
`info` tells, `ruling` asks the planner to decide, `person` says only the person can. Do first: the implementer
goes on and submits, and the change carries the notes left meanwhile. A note that is not `info` stops the task at
`noted` before it goes on (to review, to the requirement branch, to main); the planner rules on all of the task's
notes: let through, refuse (back to the implementer, and not a rework round), or ask the person, whose answer
comes back to the planner. The limits that used to ask the person (a fix that failed verification twice, sessions
that moved nothing, the round limit) and a merge conflict nobody resolved leave a note of the system's instead.
The planner may change what it planned at any time once the person approved it: a part's spec, the checks it
wrote, the parts and their dependencies, the rounds; every change is kept (`plan_changes`), and the report tells
the person. Above the planner: a check or a defect that comes from the person's own words is dropped or changed
by no agent, only replaced by the person's later words, quoted exactly; and work with defects still open is
accepted on nobody's word but the person's (`accept_as_is`, which quotes it).

A plan (v0.2, design 5.8) is several tasks of kind `dev`, with dependencies, and later one of kind
`integration` the system creates. A dev task goes todo -> in_progress -> developed -> merged (into
the requirement branch), or, marked review_first, through review first like a v0.1 task. The
integration task starts in_review on the requirement branch and ends merged into main. A task
made with v0.1's create_task has no kind and keeps v0.1's flow.

After delivery (direction 3, design 5.9): a requirement with a plan waits for the person
(`awaiting_acceptance`) once its report is written. They accept it (`delivered`, the end), or send it back in
their own words, which reopen the integration task in the same requirement: the planner takes the words in
(`intake`) and files defects that quote them; the store copies the words into a check of source `human`.
Merging main into the requirement branch may conflict (design 7.3): the integration task then goes to rework
with the conflicted files marked, an implementer resolves them (`resolve`), and the result is reviewed again.

A task's `files` are a hint (v0.12, stage 0): what the plan expects it to change. They limit nothing: every
change is committed, a defect may name any file, and two parts may name the same place. When two parts built at
once changed the same lines, merging the second into the requirement branch conflicts: that part goes to rework
with the conflicted files and the other side marked, an implementer resolves them (`resolve`), and the part is
merged (after its own review again, if it has one). Each change records the new files the commit left out
(`ignored`: caches, logs, big files) and the files it changed that the plan did not name for the task (`unplanned`).

The conversation before the plan (v0.12, stage 3, design 5.13): the person and the planner talk, as many rounds as
it takes. Every turn is kept verbatim in `turns`. The planner replies (`reply`): it asks, everything it has in one
turn, and the requirement waits for the person (`talking`); or it says the direction is settled, and its reading
of what the person wants is kept as a thing of its own (`readings`). The person says a turn (`say`) whenever they
like before they approve; `start` means "stop asking, plan with what you have", and from then on the store refuses
the planner's questions until the plan is made. A plan needs a settled direction. A person who does not agree with
the plan shown says so instead of approving: the plan is voided, the conversation goes on, and the planner plans
again. Between approval and delivery the person speaks only when asked.

The scan before the plan (v0.12, stage 4, design 5.14): once the planner says the direction is settled, a reviewer
reads the repository before any plan is written (`scans`, a session of purpose `scan`). The system hands it two
things, and the planner can change neither: the conversation, every turn as it is kept in `turns`, and the
planner's reading as it is kept in `readings`. The reviewer changes no code and hands in a report (`report_scan`):
what the person asked, where the code is, what in the code the person should still decide, where the reading
departs from the person's words. No plan is accepted before the scan that goes with the planner's latest reading
has ended: with a report, or with the system's word on why there is none (a repository with no files yet; a scan
that failed twice). Each new reading is scanned anew unless the planner says the report it has still covers it.
A person who speaks while a scan runs does not stop it (the person's decision, 2026-12-03): their turn is kept as
ever, the scan ends first, on the conversation as it was when it began, and then the planner reads their words and
the report and says whether the code is to be scanned again.

Before the first part of a plan starts (direction 2, design 5.10): an aligner (a reviewer's session, `align`)
flags conflicts and ambiguities in the parts' specs; the planner (`settle`) adopts each, revising the spec by
exact replacement, or keeps it. Only opinions: checks are never touched, and nobody asks the person.

Before the plan, when the person asked for it (direction 5, design 5.11): once the planner has no more
questions, it asks for research (`request_research`, with one sentence of focus) and ends its session; a
researcher (`research`, web search and fetch only) records up to five references to existing projects and
libraries; then the planner plans with them. References are material: the store bounds every field, and a
reference to take code from, or to add as a dependency, must carry a permissive licence.
"""

from __future__ import annotations

import functools
import json
import posixpath
import re
import secrets
import sqlite3
import time
import types
import typing
from dataclasses import dataclass

from . import limits

MAX_FAILED_FIXES = 2  # times one defect may fail verification before the planner decides on it
ROUND_LIMIT = 4  # rework rounds a task gets before the planner must rule on it
EXTRA_ROUNDS = 2  # rounds a ruling grants on top of the current one
MAX_STALLS = 2  # sessions in a row that leave the state unchanged before the planner (or a person) is brought in
MAX_REFUSALS = 2  # notes a planner may refuse on one task before it must let the next through or ask the person
MAX_NOTED = 5  # times a task may stop for the planner, with no person asked about it, before the planner must ask
MAX_NOTE = 1500  # characters of a note
MAX_TURN = 6000  # characters of one turn of the planner's in the conversation, and of its reading
PAGE_CHARS = 8000  # about how much of the conversation get_conversation returns in one call
# The four sections of a scan report (design 5.14), and how long each may be: short enough that the planner's
# harness shows a section whole. `asked` and `code` are needed; an empty `decide` or `departs` means "nothing".
SCAN_SECTIONS = {"asked": 4000, "code": 8000, "decide": 4000, "departs": 4000}
SCAN_OVER = ("done", "skipped", "failed")  # a scan that ended: with a report, or with the reason there is none
NOTE_KINDS = ("info", "ruling", "person")
# A limit of the system's that reaches the planner as a note. The second time the same one does, the person decides.
LIMIT_TOPICS = ("failed_fix", "stalled", "rounds")
MIN_QUOTE = 4  # characters a planner's quote must have, so a quote cannot be trivially short
PAUSE_FIRST_S = 15 * 60  # a usage limit that does not say when it comes back: pause this long, doubling
PAUSE_MAX_S = 2 * 3600  # up to this
MAX_CAPPED = 2  # pauses at PAUSE_MAX_S with no word on when it comes back, before a person is asked
CONTINUE_OPTION = "我已经处理好了，继续"
ROLE_WORDS = {"planner": "拆计划和写报告", "implementer": "写代码", "reviewer": "检查代码",
              "researcher": "找可以借鉴的现成项目"}

ABORT_OPTION = "终止这个需求"
# What an option of a question could do by itself before v0.12 (retry a defect, waive it, two more rounds, accept
# as is). No question carries them any more; a store made before may still hold an open one.
LEGACY_EFFECTS = ("retry", "waive", "extend", "accept")
FREE_ANSWER = "（没有选选项，自己写了回答，见 note）"  # the choice recorded for a person's own answer

SCHEMA = """
CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requirements (
    id TEXT PRIMARY KEY, text TEXT NOT NULL, status TEXT NOT NULL, report TEXT, created REAL NOT NULL,
    summary TEXT);
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL REFERENCES requirements(id), kind TEXT NOT NULL,
    text TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL REFERENCES requirements(id), title TEXT NOT NULL,
    spec TEXT NOT NULL, files TEXT NOT NULL, status TEXT NOT NULL, round INTEGER NOT NULL DEFAULT 0,
    round_limit INTEGER NOT NULL, ruling INTEGER NOT NULL DEFAULT 0, ruled INTEGER NOT NULL DEFAULT 0,
    resume_status TEXT, pending_summary TEXT, pending_submission TEXT, summary TEXT, kind TEXT, name TEXT,
    depends_on TEXT, review_first INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), text TEXT NOT NULL,
    source TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active');
CREATE TABLE IF NOT EXISTS changes (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), sha TEXT NOT NULL,
    round INTEGER NOT NULL, summary TEXT NOT NULL, author TEXT NOT NULL, submission TEXT NOT NULL,
    ignored TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS defects (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
    change_id TEXT NOT NULL REFERENCES changes(id), check_id TEXT NOT NULL REFERENCES checks(id),
    file TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL,
    failed_fixes INTEGER NOT NULL DEFAULT 0, fix_note TEXT, verify_note TEXT,
    disputed INTEGER NOT NULL DEFAULT 0, dispute_reason TEXT, ruling_note TEXT, ruling_quote TEXT,
    closed_by TEXT);
CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL REFERENCES requirements(id),
    task_id TEXT REFERENCES tasks(id), question TEXT NOT NULL, options TEXT NOT NULL,
    effects TEXT NOT NULL, status TEXT NOT NULL, raised_by TEXT NOT NULL, raised_at REAL NOT NULL,
    choice TEXT, note TEXT, new_check TEXT, answered_at REAL, detail TEXT, kind TEXT, harness TEXT);
CREATE TABLE IF NOT EXISTS sessions (
    n INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE, agent TEXT NOT NULL,
    role TEXT NOT NULL, purpose TEXT NOT NULL, requirement_id TEXT NOT NULL, task_id TEXT,
    valid INTEGER NOT NULL DEFAULT 1, pgid INTEGER, proc_start TEXT, started REAL NOT NULL,
    ended REAL, state_before TEXT NOT NULL, state_after TEXT, progressed INTEGER,
    ok INTEGER, harness_session TEXT, seconds REAL, tokens_in INTEGER, tokens_cached INTEGER,
    tokens_out INTEGER, final_text TEXT, error TEXT, harness TEXT, limited TEXT, limited_until REAL, reaped INTEGER);
CREATE TABLE IF NOT EXISTS quota_pauses (
    harness TEXT PRIMARY KEY, until REAL, error TEXT NOT NULL, streak INTEGER NOT NULL, capped INTEGER NOT NULL,
    decision_id TEXT REFERENCES decisions(id), since REAL NOT NULL, role TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS feedback (
    note_id TEXT PRIMARY KEY REFERENCES notes(id), requirement_id TEXT NOT NULL REFERENCES requirements(id),
    status TEXT NOT NULL, here INTEGER NOT NULL DEFAULT 0, refreshed INTEGER NOT NULL DEFAULT 0, check_id TEXT,
    defects TEXT, new_requirement TEXT, reason TEXT, reply INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS follows (requirement_id TEXT PRIMARY KEY REFERENCES requirements(id), follows TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reports (
    requirement_id TEXT NOT NULL REFERENCES requirements(id), n INTEGER NOT NULL, text TEXT NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (requirement_id, n));
CREATE TABLE IF NOT EXISTS alignments (
    requirement_id TEXT PRIMARY KEY REFERENCES requirements(id), status TEXT NOT NULL, started REAL NOT NULL,
    ended REAL, note TEXT);
CREATE TABLE IF NOT EXISTS align_flags (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL REFERENCES requirements(id), task_id TEXT NOT NULL REFERENCES tasks(id),
    kind TEXT NOT NULL, text TEXT NOT NULL, quote TEXT, check_id TEXT, status TEXT NOT NULL, answer TEXT, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS spec_revisions (
    task_id TEXT NOT NULL REFERENCES tasks(id), n INTEGER NOT NULL, old TEXT NOT NULL, new TEXT NOT NULL,
    flags TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY (task_id, n));
CREATE TABLE IF NOT EXISTS research (
    requirement_id TEXT PRIMARY KEY REFERENCES requirements(id), status TEXT NOT NULL, focus TEXT,
    started REAL NOT NULL, ended REAL, note TEXT);
CREATE TABLE IF NOT EXISTS refs (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL REFERENCES requirements(id), url TEXT NOT NULL,
    name TEXT NOT NULL, what TEXT NOT NULL, borrow TEXT NOT NULL, detail TEXT NOT NULL, license TEXT NOT NULL,
    last_activity TEXT NOT NULL, stars INTEGER, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS memos (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL REFERENCES requirements(id),
    task_id TEXT NOT NULL REFERENCES tasks(id), author TEXT NOT NULL, kind TEXT NOT NULL, topic TEXT,
    defect_id TEXT, text TEXT NOT NULL, change_id TEXT, status TEXT NOT NULL, verdict TEXT, reason TEXT, quote TEXT,
    decision_id TEXT, settled INTEGER NOT NULL DEFAULT 0, session INTEGER, ts REAL NOT NULL, ruled_at REAL);
CREATE TABLE IF NOT EXISTS plan_changes (
    n INTEGER PRIMARY KEY AUTOINCREMENT, requirement_id TEXT NOT NULL REFERENCES requirements(id), task_id TEXT,
    kind TEXT NOT NULL, what TEXT NOT NULL, reason TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS turns (
    n INTEGER PRIMARY KEY AUTOINCREMENT, requirement_id TEXT NOT NULL REFERENCES requirements(id),
    who TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS readings (
    n INTEGER PRIMARY KEY AUTOINCREMENT, requirement_id TEXT NOT NULL REFERENCES requirements(id),
    text TEXT NOT NULL, after_turn INTEGER NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS scans (
    n INTEGER PRIMARY KEY AUTOINCREMENT, requirement_id TEXT NOT NULL REFERENCES requirements(id),
    reading INTEGER NOT NULL, status TEXT NOT NULL, asked TEXT, code TEXT, decide TEXT, departs TEXT, note TEXT,
    started REAL NOT NULL, ended REAL);
CREATE TABLE IF NOT EXISTS events (
    n INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL,
    action TEXT NOT NULL, ok INTEGER NOT NULL, session INTEGER, detail TEXT NOT NULL);
"""

# Which roles may take which action. `system` is the scheduler, `human` is the command line.
ALLOWED = {
    "submit_requirement": {"human"},
    "approve_plan": {"human"},
    # v0.12, stage 3 (design 5.13): the conversation before the plan.
    "say": {"human"},
    "start": {"human"},
    "reply": {"planner"},
    "get_conversation": {"planner", "system"},
    # v0.12, stage 4 (design 5.14): the reviewer's scan of the code, after the direction is settled, before the plan.
    "begin_scan": {"system"},
    "report_scan": {"reviewer"},
    "skip_scan": {"system"},
    "end_scan": {"system"},
    "get_scan": {"planner", "system"},
    "answer_decision": {"human"},
    "get_requirement": {"planner", "reviewer", "researcher", "system"},
    "create_task": {"planner"},
    "create_plan": {"planner"},
    "create_integration": {"system"},
    "get_task": {"planner", "implementer", "reviewer", "system"},
    "start_work": {"system"},
    "submit_change": {"implementer"},
    "record_change": {"system"},
    "mark_fixed": {"implementer"},
    "report_defect": {"reviewer"},
    "verify_fix": {"reviewer"},
    "finish_review": {"reviewer"},
    "dismiss_defect": {"planner"},
    "extend_rounds": {"planner"},
    "write_report": {"planner"},
    # v0.12, stages 1 and 2 (design 5.12): only the planner asks the person; the others leave it a note.
    "escalate": {"planner", "system"},
    "leave_note": {"implementer", "reviewer"},
    "rule_note": {"planner"},
    "system_note": {"system"},
    "hold_for_notes": {"system"},
    "set_check": {"planner"},
    "amend_plan": {"planner"},
    "accept_as_is": {"planner"},
    "merge": {"system"},
    "begin_session": {"system"},
    "revoke_sessions": {"system"},
    "set_session_process": {"system"},
    "end_session": {"system"},
    "repair_pauses": {"system"},
    # Direction 3 (design 5.9, 7.3).
    "accept_delivery": {"human", "system"},
    "send_back": {"human"},
    "reply_delivery": {"human"},
    "accept_for_person": {"planner"},
    "file_feedback": {"planner"},
    "propose_new_requirement": {"planner"},
    "void_check": {"planner"},
    "record_main_merged": {"system"},
    "record_conflict": {"system"},
    # Direction 2 (design 5.10).
    "begin_alignment": {"system"},
    "flag_issue": {"reviewer"},
    "finish_alignment": {"reviewer"},
    "revise_spec": {"planner"},
    "answer_flag": {"planner"},
    "end_alignment": {"system"},
    # Direction 5 (design 5.11).
    "request_research": {"planner"},
    "add_reference": {"researcher"},
    "finish_research": {"researcher"},
    "end_research": {"system"},
}
READ_ONLY = {"get_requirement", "get_task", "get_conversation", "get_scan"}
# A handler may return facts for the event log alone under this key: the caller never sees them.
LOG_ONLY = "_log_only"
# Actions whose arguments are bound by the session, never chosen by the model.
BOUND = ("requirement_id", "task_id")

TERMINAL_TASK = {"merged", "aborted", "void"}
TERMINAL_REQUIREMENT = {"delivered", "aborted"}
TALKING = "talking"  # the planner asked, and the person has not answered yet (design 5.13)
BEFORE_APPROVAL = ("draft", TALKING, "awaiting_approval")  # the person and the planner still talk
AWAITING = "awaiting_acceptance"  # delivered, waiting for the person to accept or send it back (design 5.9)
OPEN_FEEDBACK = ("open", "asked")  # a send-back not yet taken in: waiting for the planner, or for the person
ALIGNING = ("aligning", "settling")  # an alignment under way: no part may start (design 5.10)
MAX_FLAGS = 30
# Direction 5 (design 5.11): what a researcher may record. Web pages are untrusted, and whatever it writes
# flows on to the planner, so every field is bounded.
MAX_REFS = 5
REF_LIMITS = {"url": 300, "name": 100, "what": 300, "detail": 800, "license": 60, "last_activity": 60}
MAX_FOCUS = 300
MAX_RESEARCH_NOTE = 400
BORROW = ("code", "library", "structure", "edge_cases")
# Licences whose code may be copied, or whose package may be added as a dependency (2026-11-30, E3): the
# permissive ones, which ask only that their notice is kept. The researcher writes a licence as the page states it
# ("MIT License", "Apache License, Version 2.0", "MIT OR Apache-2.0"), so it is normalised first; anything not
# recognised is not permissive.
PERMISSIVE = {"mit", "mit-0", "isc", "0bsd", "bsd-2-clause", "bsd-3-clause", "bsd", "apache-2.0", "apache",
              "unlicense", "zlib", "cc0-1.0", "cc0", "bsl-1.0", "wtfpl", "python-2.0", "psf-2.0", "blueoak-1.0.0"}
LICENCE_ALIASES = {"apache-2": "apache-2.0", "apache2": "apache-2.0", "apache-2.0.0": "apache-2.0",
                   "bsd-zero-clause": "0bsd", "zero-clause-bsd": "0bsd", "bsd-3": "bsd-3-clause",
                   "bsd-2": "bsd-2-clause", "new-bsd": "bsd-3-clause", "modified-bsd": "bsd-3-clause",
                   "simplified-bsd": "bsd-2-clause", "freebsd": "bsd-2-clause", "boost-1.0": "bsl-1.0",
                   "boost": "bsl-1.0", "cc0-1.0-universal": "cc0-1.0", "mit-no-attribution": "mit-0", "expat": "mit",
                   "python-foundation": "psf-2.0", "psf": "psf-2.0", "isc-open-source": "isc"}
MAX_STARS = 10 ** 9


def _one_licence(text: str) -> bool:
    t = re.split(r"\s+with\s+", text)[0]  # "Apache-2.0 WITH LLVM-exception": judged by the licence itself
    t = re.sub(r"[,;:\"']", " ", t)
    t = re.sub(r"\b(the|software|version|licen[cs]e[sd]?)\b", " ", t)
    t = re.sub(r"\bv(?=\d)", "", t)  # "Apache v2"
    words = re.sub(r"\s+", "-", t.strip()).strip("-")
    return LICENCE_ALIASES.get(words, words) in PERMISSIVE


def permissive(license: str) -> bool:
    """Is this licence permissive? An SPDX-style expression counts when one alternative of an OR is, and every
    part of an AND; "MIT / Apache-2.0" is read as an OR."""
    text = re.sub(r"[()]", " ", (license or "").casefold()).strip()
    if not text:
        return False
    return any(all(_one_licence(part.strip()) for part in re.split(r"\s+and\s+", alt) if part.strip())
               and alt.strip() for alt in re.split(r"\s+or\s+|\s*/\s*", text))


class RuleError(Exception):
    """An action the rules forbid. The message is written for whoever tried it."""


@dataclass
class Ctx:
    actor: str
    role: str
    requirement_id: str | None = None
    task_id: str | None = None
    session: int | None = None


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def owns(files: list[str], path: str) -> bool:
    """Does a plan's file list name this path: the file itself, or a directory above it (named with a trailing
    slash)? Since v0.12 this decides nothing but what is listed as `unplanned` on a change.
    The path is normalised first, so `tests/../secret.py` is `secret.py`, not something under `tests/`."""
    path = posixpath.normpath(path.strip())
    if path.startswith("/") or path == ".." or path.startswith("../"):
        return False
    return any(path == f or (f.endswith("/") and path.startswith(f)) for f in files)


def cycle(deps: dict[str, list[str]]) -> list[str] | None:
    """A dependency cycle as a list of names, or None."""
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> list[str] | None:
        state[node] = 1
        for nxt in deps.get(node, []):
            if state.get(nxt) == 1:
                return path[path.index(nxt):] + [nxt] if nxt in path else [node, nxt]
            if state.get(nxt) is None:
                found = visit(nxt, path + [nxt])
                if found:
                    return found
        state[node] = 2
        return None

    for start in deps:
        if state.get(start) is None:
            found = visit(start, [start])
            if found:
                return found
    return None


def _matches(value, hint) -> bool:
    origin = typing.get_origin(hint)
    if hint is typing.Any:
        return True
    if origin in (typing.Union, types.UnionType):
        return any(_matches(value, h) for h in typing.get_args(hint))
    if hint is type(None):
        return value is None
    if origin is list:
        (item,) = typing.get_args(hint) or (typing.Any,)
        return isinstance(value, list) and all(_matches(v, item) for v in value)
    if origin is dict:
        key, val = typing.get_args(hint) or (typing.Any, typing.Any)
        return isinstance(value, dict) and all(_matches(k, key) and _matches(v, val) for k, v in value.items())
    if hint is bool:
        return isinstance(value, bool)
    if hint is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if hint is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(hint, type):
        return isinstance(value, hint)
    return True


def _describe(hint) -> str:
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin in (typing.Union, types.UnionType):
        return " or ".join(_describe(h) for h in args if h is not type(None))
    if origin is list:
        return f"a list of {_describe(args[0]).removeprefix('a ').removeprefix('an ')}s" if args else "a list"
    if origin is dict:
        key, val = args or (str, str)
        return f"an object mapping {_describe(key).removeprefix('a ')}s to {_describe(val).removeprefix('a ')}s"
    if hint is dict:
        return "an object"
    return {bool: "true or false", int: "an integer", float: "a number", str: "a string"}.get(hint, str(hint))


@functools.cache
def _hints(handler) -> dict:
    return {k: v for k, v in typing.get_type_hints(handler).items() if k != "return"}


def _check_types(handler, args: dict) -> None:
    """Arguments come from a model; a string where a list belongs would otherwise be iterated
    character by character and slip past rules like "at least two checks"."""
    hints = _hints(getattr(handler, "__func__", handler))  # the function, not the bound method: no Store kept alive
    for name, value in args.items():
        if name in hints and not _matches(value, hints[name]):
            raise RuleError(f"`{name}` must be {_describe(hints[name])}, got {type(value).__name__}")


class Store:
    def __init__(self, path: str):
        self.path = path
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._upgrade()

    UPGRADES = (("tasks", "summary", "TEXT"), ("decisions", "detail", "TEXT"),  # columns older stores lack
                ("decisions", "kind", "TEXT"), ("decisions", "harness", "TEXT"),
                ("sessions", "harness", "TEXT"), ("sessions", "limited", "TEXT"),
                ("sessions", "limited_until", "REAL"), ("sessions", "reaped", "INTEGER"),
                ("requirements", "summary", "TEXT"), ("tasks", "kind", "TEXT"),
                ("tasks", "name", "TEXT"), ("tasks", "depends_on", "TEXT"),
                ("tasks", "review_first", "INTEGER NOT NULL DEFAULT 0"),
                ("tasks", "conflict", "TEXT"), ("defects", "from_person", "INTEGER NOT NULL DEFAULT 0"),
                ("checks", "void_quote", "TEXT"), ("checks", "voided_by", "TEXT"),
                ("requirements", "research", "INTEGER NOT NULL DEFAULT 0"),
                # v0.12, stage 0: the other side of a conflict between two parts; what a change touched that
                # the plan did not name. A store made before has neither: old changes read as "nothing unplanned".
                ("tasks", "conflict_with", "TEXT"), ("changes", "unplanned", "TEXT NOT NULL DEFAULT '[]'"),
                # v0.12, stages 1 and 2: a check drawn from the person's words (with the quote), what replaced it,
                # and when it was made (only words later than that can replace it); a task sent back by a refused
                # note, and how often it stopped for the planner; which role asked a question; why a spec changed.
                ("checks", "from_person", "INTEGER NOT NULL DEFAULT 0"), ("checks", "quote", "TEXT"),
                ("checks", "replaced_by", "TEXT"), ("checks", "ts", "REAL"),
                ("tasks", "redo", "INTEGER NOT NULL DEFAULT 0"), ("tasks", "noted_n", "INTEGER NOT NULL DEFAULT 0"),
                ("decisions", "role", "TEXT"), ("spec_revisions", "reason", "TEXT"),
                # v0.12, stage 3: has the planner said the direction is settled since the person last spoke; did the
                # person say "start"; the last turn the planner read; a session that loaded an earlier one. A
                # requirement of an older store has no conversation: it reads as "not settled, nothing said".
                ("requirements", "settled", "INTEGER NOT NULL DEFAULT 0"),
                ("requirements", "start_now", "INTEGER NOT NULL DEFAULT 0"),
                ("requirements", "read_turn", "INTEGER NOT NULL DEFAULT 0"), ("sessions", "resumed", "INTEGER"),
                # v0.12, stage 4: the scan that goes with a reading (made for it, or an earlier one the planner
                # kept). A reading of an older store has none: its scan is made before the next plan.
                ("readings", "scan", "INTEGER"),
                # The last turn there was when a scan began: what the reviewer is handed ends there, whatever is
                # said while it runs.
                ("scans", "upto", "INTEGER"),
                # The terminal page (2026-12-04): words on a delivery that do not say whether they accept it.
                ("feedback", "reply", "INTEGER NOT NULL DEFAULT 0"))

    def _missing_columns(self) -> list[tuple[str, str, str]]:
        have: dict[str, set[str]] = {}
        for table, _, _ in self.UPGRADES:
            if table not in have:
                have[table] = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
        return [(t, c, k) for t, c, k in self.UPGRADES if c not in have[t]]

    def _upgrade(self) -> None:
        """Add the columns an older store lacks. The web page opens a store from several threads at
        once (the scheduler and each request), so the check and the ALTER run under the write lock:
        whoever comes second waits, looks again, and finds nothing left to add."""
        if not self._missing_columns():  # the usual case: no write lock for a store that is up to date
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for table, column, kind in self._missing_columns():
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self.db.close()

    # --- the two entry points ----------------------------------------------------------------

    def act(self, actor: str, role: str, action: str, /, **args) -> dict:
        """Run `action` as a trusted caller (the scheduler or the person). Refusals raise RuleError."""
        ctx = Ctx(actor, role, args.pop("requirement_id", None), args.pop("task_id", None))
        return self._run(ctx, action, args)

    def act_session(self, token: str, action: str, /, **args) -> dict:
        """Run `action` for an agent. Who it is, and which requirement and task it works on, come
        from the session the token names; the model cannot choose them."""
        row = self._one("SELECT * FROM sessions WHERE token = ?", token)
        if row is None:
            self._log(Ctx("unknown", "unknown"), action, False, {"args": args, "refused": "unknown session token"})
            raise RuleError("unknown session token")
        ctx = Ctx(row["agent"], row["role"], row["requirement_id"], row["task_id"], row["n"])
        if any(k in args for k in BOUND):
            self._log(ctx, action, False, {"args": args, "refused": "bound argument passed"})
            raise RuleError("the requirement and task are fixed by your session; do not pass them")
        return self._run(ctx, action, args, token=token)

    def _run(self, ctx: Ctx, action: str, args: dict, token: str | None = None) -> dict:
        try:
            if ctx.role not in ALLOWED.get(action, ()):
                raise RuleError(f"role `{ctx.role}` may not {action}")
            handler = getattr(self, f"_{action}")
            _check_types(handler, args)
            self.db.execute("BEGIN IMMEDIATE")
            try:
                # Checked inside the write lock: a revocation committed a moment ago must stop this call.
                if token is not None and not self._one("SELECT valid FROM sessions WHERE token = ?", token)["valid"]:
                    raise RuleError("this session has ended and its token was revoked; a newer session owns this "
                                    "work. Stop now.")
                result = handler(ctx, **args)
                stats = result.pop(LOG_ONLY, None) if isinstance(result, dict) else None
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        except (TypeError, AttributeError, ValueError, KeyError) as bad:  # the caller's mistake, logged like a refusal
            self._log(ctx, action, False, {"args": args, "refused": f"bad arguments: {bad}"})
            raise RuleError(f"bad arguments for {action}: {bad}") from None
        except RuleError as refusal:
            self._log(ctx, action, False, {"args": args, "refused": str(refusal)})
            raise
        detail = {"args": args, "result": "…" if action in READ_ONLY else result}
        if stats:
            detail["stats"] = stats
        self._log(ctx, action, True, detail)
        return result

    def _log(self, ctx: Ctx, action: str, ok: bool, detail: dict) -> None:
        detail["requirement"], detail["task"] = self._where(ctx, detail)
        self.db.execute("INSERT INTO events (ts, actor, role, action, ok, session, detail) VALUES (?,?,?,?,?,?,?)",
                        (time.time(), ctx.actor, ctx.role, action, int(ok), ctx.session,
                         json.dumps(detail, ensure_ascii=False, default=str)))

    def _where(self, ctx: Ctx, detail: dict) -> tuple[str | None, str | None]:
        """Which requirement and task an event belongs to, so the log can be read per requirement."""
        rid, tid = ctx.requirement_id, ctx.task_id
        result = detail.get("result") if isinstance(detail.get("result"), dict) else {}
        args = detail.get("args") if isinstance(detail.get("args"), dict) else {}
        tid = tid or result.get("task_id")
        rid = rid or result.get("requirement_id")
        if not rid and isinstance(args.get("decision_id"), str):
            row = self._one("SELECT requirement_id, task_id FROM decisions WHERE id = ?", args["decision_id"])
            if row:
                rid, tid = row["requirement_id"], tid or row["task_id"]
        if not rid and isinstance(tid, str):
            row = self._one("SELECT requirement_id FROM tasks WHERE id = ?", tid)
            rid = row["requirement_id"] if row else None
        return rid, tid

    # --- helpers -----------------------------------------------------------------------------

    def _one(self, sql, *params):
        return self.db.execute(sql, params).fetchone()

    def _all(self, sql, *params) -> list[dict]:
        return [dict(row) for row in self.db.execute(sql, params)]

    def _next_id(self, prefix: str, table: str) -> str:
        """The highest number in use plus one, not the row count plus one: with a row deleted (a
        store rewound for a replay), a count would hand out an id that is still taken."""
        row = self._one(f"SELECT MAX(CAST(SUBSTR(id, {len(prefix) + 2}) AS INTEGER)) AS n FROM {table} "
                        "WHERE id LIKE ?", f"{prefix}-%")
        return f"{prefix}-{(row['n'] or 0) + 1}"

    def _requirement(self, requirement_id: str | None) -> sqlite3.Row:
        row = self._one("SELECT * FROM requirements WHERE id = ?", requirement_id)
        if row is None:
            raise RuleError(f"no requirement {requirement_id}")
        return row

    def _task(self, task_id: str | None) -> sqlite3.Row:
        if not task_id:
            raise RuleError("this action needs a task, and none is bound to this session")
        row = self._one("SELECT * FROM tasks WHERE id = ?", task_id)
        if row is None:
            raise RuleError(f"no task {task_id}")
        return row

    def _require(self, task: sqlite3.Row, *statuses: str) -> None:
        if task["status"] not in statuses:
            raise RuleError(f"task {task['id']} is `{task['status']}`; this needs it to be "
                            f"{' or '.join(f'`{s}`' for s in statuses)}")

    def _defects(self, task_id: str, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return self._all(f"SELECT * FROM defects WHERE task_id = ? AND status IN ({marks}) ORDER BY "
                         "CAST(SUBSTR(id, 3) AS INTEGER)", task_id, *statuses)

    def _defect(self, task_id: str, defect_id: str) -> sqlite3.Row:
        row = self._one("SELECT * FROM defects WHERE id = ? AND task_id = ?", defect_id, task_id)
        if row is None:
            raise RuleError(f"no defect {defect_id} on {task_id}")
        return row

    def _plan_tasks(self, requirement_id: str, kind: str = "dev") -> list[dict]:
        return self._all("SELECT * FROM tasks WHERE requirement_id = ? AND status != 'void' AND kind = ? "
                         "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", requirement_id, kind)

    def _task_files(self, task) -> list[str]:
        """The files the plan names for a task (a hint, v0.12): its own; for the integration task, those of every
        part of its plan."""
        if task["kind"] == "integration":  # every part's, and any a send-back added to it (design 5.9, C6)
            files = [f for t in self._plan_tasks(task["requirement_id"]) for f in json.loads(t["files"])]
            return files + [f for f in json.loads(task["files"]) if f not in files]
        return json.loads(task["files"])

    def _task_check_ids(self, task) -> list[str]:
        """The checks a task answers to: its own; for the integration task, every part's too (referred to,
        not copied, so what a person changes on a part's check holds for the whole)."""
        ids = [task["id"]]
        if task["kind"] == "integration":
            ids = [t["id"] for t in self._plan_tasks(task["requirement_id"])] + ids
        return ids

    def _checks_of(self, task) -> list[dict]:
        ids = self._task_check_ids(task)
        marks = ",".join("?" * len(ids))
        return self._all(f"SELECT id, text, source FROM checks WHERE task_id IN ({marks}) AND status = 'active' "
                         "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", *ids)

    def _waiting_on(self, task) -> list[dict]:
        """The tasks this dev task depends on that are not yet merged into the requirement branch."""
        deps = json.loads(task["depends_on"] or "[]")
        return [self._task(d) for d in deps if self._task(d)["status"] != "merged"]

    def _active_tasks(self, requirement_id: str) -> list[dict]:
        return self._all("SELECT * FROM tasks WHERE requirement_id = ? AND status != 'void' "
                         "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", requirement_id)

    def _open_decision(self, requirement_id: str) -> sqlite3.Row | None:
        """The first open question on this requirement, on any of its tasks or on itself. An account question
        (design 8.6) is not one: it only pauses the sessions that use that account, wherever they are."""
        return self._one("SELECT * FROM decisions WHERE requirement_id = ? AND status = 'open' AND kind IS NULL "
                         "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER) LIMIT 1", requirement_id)

    def _open_on(self, requirement_id: str, task_id: str | None) -> sqlite3.Row | None:
        """The open question on one task, or (task None) on the requirement itself. A question on a part of a
        plan stops that part and what waits for it; one on the requirement stops all of it (design 6.3)."""
        if task_id:
            return self._one("SELECT * FROM decisions WHERE requirement_id = ? AND status = 'open' AND kind IS NULL "
                             "AND task_id = ? LIMIT 1", requirement_id, task_id)
        return self._one("SELECT * FROM decisions WHERE requirement_id = ? AND status = 'open' AND kind IS NULL "
                         "AND task_id IS NULL LIMIT 1", requirement_id)

    def _open_accounts(self, requirement_id: str | None = None) -> list[dict]:
        return self._all("SELECT * FROM decisions WHERE status = 'open' AND kind = 'account' AND "
                         "(? IS NULL OR requirement_id = ?) ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)",
                         requirement_id, requirement_id)

    def _req_of(self, ctx: Ctx) -> str:
        if ctx.requirement_id:
            return ctx.requirement_id
        return self._task(ctx.task_id)["requirement_id"]

    def _human_words(self, requirement_id: str, since: float | None = None) -> list[str]:
        """Everything a person wrote about this requirement, verbatim: what a planner may quote. And the option
        they picked of a question the planner asked: the planner wrote those words, the person said yes to them,
        and the planner carries the answer out (v0.12). With `since`, only what they said after that moment."""
        after = since if since is not None else -1.0
        words = [] if since is not None else [self._requirement(requirement_id)["text"]]
        words += [r["text"] for r in self._all("SELECT text FROM notes WHERE requirement_id = ? AND ts > ?",
                                               requirement_id, after)]
        # Every turn the person said in the conversation (v0.12, stage 3), verbatim.
        words += [r["text"] for r in self._all("SELECT text FROM turns WHERE requirement_id = ? AND who = 'person' "
                                               "AND kind = 'say' AND ts > ?", requirement_id, after)]
        for d in self._all("SELECT note, choice, role FROM decisions WHERE requirement_id = ? AND status = 'answered' "
                           "AND kind IS NULL AND answered_at > ?", requirement_id, after):
            words.append(d["note"])
            if d["role"] == "planner" and d["choice"] != ABORT_OPTION and not (d["choice"] or "").startswith("closed:"):
                words.append(d["choice"])
        if since is None:
            words += [r["text"] for r in self._all(
                "SELECT c.text FROM checks c JOIN tasks t ON c.task_id = t.id WHERE t.requirement_id = ? "
                "AND c.source = 'human' AND c.status = 'active'", requirement_id)]
        return [_norm(w) for w in words if w]

    def _later_quote(self, requirement_id: str, quote: str, since: float, what: str) -> str:
        """The one way past the rule that no agent drops or changes what comes from the person's own words:
        their later words, quoted exactly."""
        q = _norm(quote)
        if len(q) < MIN_QUOTE or not any(q in words for words in self._human_words(requirement_id, since=since)):
            raise RuleError(f"{what} comes from the person's own words: no agent can drop or change it. Only the "
                            "person's later words can: quote them exactly (an answer they gave, or words they wrote, "
                            f"after it; at least {MIN_QUOTE} characters). If they have said nothing since, ask them "
                            "with escalate.")
        return q

    def _check_quote(self, requirement_id: str, quote: str) -> str:
        quote = _norm(quote)
        if len(quote) < MIN_QUOTE:
            raise RuleError(f"quote at least {MIN_QUOTE} characters, copied exactly from the requirement or "
                            "from what a person wrote")
        if not any(quote in words for words in self._human_words(requirement_id)):
            raise RuleError("the quote is not copied exactly from the requirement or from anything a person "
                            "wrote (their turns in the conversation, notes, answers, checks of source `human`). Copy "
                            "the words, do not paraphrase.")
        return quote

    # --- the conversation (v0.12, stage 3, design 5.13) ------------------------------------------------

    def _turn(self, rid: str, who: str, kind: str, text: str) -> int:
        """One turn of the conversation, kept exactly as it was said. Nothing ever changes a turn."""
        return self.db.execute("INSERT INTO turns (requirement_id, who, kind, text, ts) VALUES (?,?,?,?,?)",
                               (rid, who, kind, text, time.time())).lastrowid

    def _last_said(self, rid: str) -> int:
        """The number of the person's latest spoken turn (0: they have said nothing since the requirement)."""
        return self._one("SELECT MAX(n) AS n FROM turns WHERE requirement_id = ? AND who = 'person' AND kind = 'say'",
                         rid)["n"] or 0

    def _heard(self, rid: str) -> None:
        """The planner acts on the conversation only once it has read all of it: the person may say a turn while
        a session of the planner's is under way."""
        if self._last_said(rid) > self._requirement(rid)["read_turn"]:
            raise RuleError("the person said something since you last read the conversation: call get_requirement "
                            "(or get_conversation), take their words in, and then go on")

    def _read_by_planner(self, ctx: Ctx, rid: str) -> None:
        if ctx.role == "planner":
            self.db.execute("UPDATE requirements SET read_turn = (SELECT COALESCE(MAX(n), 0) FROM turns WHERE "
                            "requirement_id = ?) WHERE id = ?", (rid, rid))

    def _settled(self, rid: str) -> None:
        """A plan (and the research before it) needs a direction the planner said is settled, after everything
        the person said: its reading of the requirement is then on record (design 5.13)."""
        self._heard(rid)
        req = self._requirement(rid)
        if not req["settled"]:
            raise RuleError("say first that the direction is settled: call reply (kind `settled`) with `reading`, "
                            "what you understand the person wants. "
                            + ("The person said to start: put every assumption you make into the reading, and into "
                               "the plan's summary." if req["start_now"] else
                               "If something that would change the plan is still open, ask it with reply (kind "
                               "`ask`) instead."))

    def _reading(self, rid: str) -> str | None:
        row = self._one("SELECT text FROM readings WHERE requirement_id = ? ORDER BY n DESC LIMIT 1", rid)
        return row["text"] if row else None

    def _conversation(self, rid: str) -> list[dict]:
        """Everything the person and FreeHands said to each other on one requirement, in the order it was said:
        the turns before the plan, and the questions asked later with their answers. One conversation, read from
        where each fact is kept (`turns`, `decisions`), so it cannot drift from them. `i` counts from 1 and never
        changes for an entry: later entries are only ever added after it."""
        said = [{"ts": t["ts"], "who": t["who"], "kind": t["kind"], "text": t["text"], "turn": t["n"]}
                for t in self._all("SELECT * FROM turns WHERE requirement_id = ? ORDER BY n", rid)]
        for d in self._all("SELECT * FROM decisions WHERE requirement_id = ? AND kind IS NULL ORDER BY raised_at", rid):
            who = "planner" if d["role"] == "planner" else "system"
            said.append({"ts": d["raised_at"], "who": who, "kind": "question", "text": d["question"],
                         "options": json.loads(d["options"]), "decision_id": d["id"],
                         "answered": d["status"] == "answered" and not (d["choice"] or "").startswith("closed:")})
            if said[-1]["answered"]:
                said.append({"ts": d["answered_at"] or d["raised_at"], "who": "person", "kind": "answer",
                             "text": d["note"] or "", "choice": d["choice"], "decision_id": d["id"]})
        said.sort(key=lambda e: e["ts"])
        return [dict(e, i=i + 1) for i, e in enumerate(said)]

    def _conversation_view(self, rid: str) -> dict:
        """The conversation as an agent reads it. The newest turns come last, and the whole is the last thing in
        get_requirement: a harness that cuts a long tool result down to its beginning and end still shows them."""
        req = self._requirement(rid)
        turns = []
        for e in self._conversation(rid):
            turn = {"i": e["i"], "who": e["who"], "kind": e["kind"], "text": e["text"]}
            for key in ("options", "choice", "answered"):
                if key in e:
                    turn[key] = e[key]
            turns.append(turn)
        return {"person_said_start": bool(req["start_now"]), "direction_settled": bool(req["settled"]),
                "waits_for": {"draft": "the planner", TALKING: "the person", "awaiting_approval": "the person"}.get(
                    req["status"]),
                "your_reading": self._reading(rid), "turns": turns}

    def _get_conversation(self, ctx, after: int = 0) -> dict:
        """The conversation in pages, for a session that could not read all of it in get_requirement: the turns
        after number `after`, about PAGE_CHARS characters of them, and where to go on from."""
        rid = self._req_of(ctx)
        view = self._conversation_view(rid)
        page, size = [], 0
        for turn in view["turns"]:
            if turn["i"] <= after:
                continue
            if page and size + len(turn["text"]) > PAGE_CHARS:
                break
            page.append(turn)
            size += len(turn["text"])
        more = page[-1]["i"] if page and page[-1]["i"] < len(view["turns"]) else None
        if more is None:  # read to the end: nothing the person said is news to the planner any more
            self._read_by_planner(ctx, rid)
        return {**{k: v for k, v in view.items() if k != "turns"}, "turns": page, "more_after": more,
                "of": len(view["turns"])}

    # --- the scan before the plan (v0.12, stage 4, design 5.14) ---------------------------------------

    def _latest_reading(self, rid: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM readings WHERE requirement_id = ? ORDER BY n DESC LIMIT 1", rid)

    def _scan(self, rid: str) -> sqlite3.Row | None:
        """The scan that goes with the planner's latest reading: the one made for it, or an earlier one the
        planner kept when it gave that reading. None while the reading has none yet."""
        reading = self._latest_reading(rid)
        if reading is None or reading["scan"] is None:
            return None
        return self._one("SELECT * FROM scans WHERE n = ?", reading["scan"])

    def _reported(self, rid: str) -> sqlite3.Row | None:
        """The latest scan of this requirement that ended with a report."""
        return self._one("SELECT * FROM scans WHERE requirement_id = ? AND status = 'done' ORDER BY n DESC LIMIT 1", rid)

    def _scanned(self, rid: str) -> None:
        """No plan before the scan that goes with the planner's latest reading has ended (design 5.14): with the
        reviewer's report, or with the system's word on why there is none. The planner cannot make one go faster
        or do without it; all it does is end its session, and the scheduler runs the scan."""
        scan = self._scan(rid)
        if scan is None or scan["status"] not in SCAN_OVER:
            raise RuleError("the reviewer scans the code before the plan, and the scan for your latest reading has "
                            "not ended yet" + (" (it is under way)" if scan is not None and scan["status"] == "scanning"
                                               else "") + ". End your session now: the system runs the scan, and "
                            "you make the plan in the session after it, where get_scan shows its report")

    def _scanning(self, rid: str) -> sqlite3.Row:
        row = self._one("SELECT * FROM scans WHERE requirement_id = ? AND status = 'scanning' ORDER BY n DESC LIMIT 1", rid)
        if row is None:
            raise RuleError("no scan of the code is under way on this requirement (it ended, or a newer reading of "
                            "the planner's overtook it); end your session")
        return row

    def _begin_scan(self, ctx) -> dict:
        """The system starts the scan that goes with the planner's latest reading. What the reviewer is handed is
        fixed here, by number: that reading, and every turn said so far. Neither can change afterwards, since
        nothing in the store changes a turn or a reading."""
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "draft" or not req["settled"]:
            raise RuleError(f"requirement {rid} is `{req['status']}`" + ("" if req["settled"] else ", and the planner "
                            "has not said the direction is settled") + "; the code is scanned once the direction is "
                            "settled, before the plan")
        reading = self._latest_reading(rid)
        if reading is None:
            raise RuleError(f"the planner has given no reading of {rid} yet")
        current = self._scan(rid)
        if current is not None and current["status"] != "cancelled":
            raise RuleError(f"the planner's latest reading of {rid} has its scan already (it is `{current['status']}`)")
        # One scan at a time: one still under way for an earlier reading has been overtaken by this reading.
        self.db.execute("UPDATE scans SET status = 'cancelled', ended = ?, note = 'the planner gave a newer reading' "
                        "WHERE requirement_id = ? AND status = 'scanning'", (time.time(), rid))
        turns = [t["n"] for t in self._all("SELECT n FROM turns WHERE requirement_id = ? ORDER BY n", rid)]
        n = self.db.execute("INSERT INTO scans (requirement_id, reading, status, started, upto) VALUES "
                            "(?,?, 'scanning', ?, ?)", (rid, reading["n"], time.time(), turns[-1] if turns else 0)).lastrowid
        self.db.execute("UPDATE readings SET scan = ? WHERE n = ?", (n, reading["n"]))
        return {"requirement_id": rid, "scan": n, "status": "scanning", "reading": reading["n"], "turns": turns}

    def _scan_brief(self, rid: str) -> dict:
        """What the system hands the reviewer that scans (design 5.14), read from where each is kept: the
        requirement as the person wrote it, every turn of the conversation exactly as stored (`turns`), and the
        planner's reading exactly as it gave it (`readings`). The planner has no action that changes any of the
        three, and none that adds a word of its own here. The conversation ends where it stood when the scan
        began: what the person says while the scan runs is the planner's to take in first, and the report stays
        the report on one reading and the turns that reading was made from, however often the reviewer reads."""
        scan = self._scanning(rid)
        view = {"requirement": {"id": rid, "text": self._requirement(rid)["text"]},
                "conversation": [{"who": t["who"], "kind": t["kind"], "text": t["text"]} for t in self._all(
                    "SELECT who, kind, text FROM turns WHERE requirement_id = ? AND (? IS NULL OR n <= ?) ORDER BY n",
                    rid, scan["upto"], scan["upto"])],
                "planner_reading": self._one("SELECT text FROM readings WHERE n = ?", scan["reading"])["text"]}
        # What a person wrote elsewhere, when there is any (a requirement older than the conversation, or a
        # question of the system's own they answered): their words as well.
        notes = self._all("SELECT kind, text FROM notes WHERE requirement_id = ? ORDER BY ts", rid)
        if notes:
            view["human_notes"] = notes
        answers = self._answers(rid, None, every=True)
        if answers:
            view["human_answers"] = answers
        earlier = self._reported(rid)
        if earlier is not None:  # its own report on an earlier reading: where to start from, not what to hand in
            view["your_earlier_report"] = {k: earlier[k] or "" for k in SCAN_SECTIONS}
        return view

    def _report_scan(self, ctx, asked: str, code: str, decide: str = "", departs: str = "") -> dict:
        """The reviewer hands in its scan, in four sections. All or nothing: a refusal keeps nothing and names
        everything to change."""
        rid = self._req_of(ctx)
        scan = self._scanning(rid)
        given = {"asked": asked, "code": code, "decide": decide, "departs": departs}
        problems = [f"`{k}` is {len(given[k])} characters, and at most {n} fit: keep paths, names and signatures, "
                    "cut prose" for k, n in SCAN_SECTIONS.items() if len(given[k]) > n]
        if not asked.strip():
            problems.append("`asked` is empty: list what the person asked, each line with their words quoted")
        if not code.strip():
            problems.append("`code` is empty: say where the work lands; if nothing in the repository bears on it, "
                            "say so in one line")
        if problems:
            raise RuleError("the report was not taken; change these and call report_scan again: " + "; ".join(problems))
        self.db.execute("UPDATE scans SET status = 'done', ended = ?, asked = ?, code = ?, decide = ?, departs = ? "
                        "WHERE n = ?", (time.time(), asked.strip(), code.strip(), decide.strip(), departs.strip(),
                                        scan["n"]))
        return {"scan": scan["n"], "status": "done", "note": "End your session."}

    def _close_scan(self, ctx, status: str, note: str) -> dict:
        rid = self._req_of(ctx)
        row = self._one("SELECT * FROM scans WHERE requirement_id = ? AND status = 'scanning' ORDER BY n DESC LIMIT 1", rid)
        if row is None:
            raise RuleError(f"no scan of the code is under way on {rid}")
        if not note.strip():
            raise RuleError("say in `note` why there is no report: the planner reads it, and so does the person")
        self.db.execute("UPDATE scans SET status = ?, ended = ?, note = ? WHERE n = ?",
                        (status, time.time(), note.strip()[:500], row["n"]))
        return {"requirement_id": rid, "scan": row["n"], "status": status}

    def _skip_scan(self, ctx, note: str) -> dict:
        """The system found nothing for a reviewer to read (a repository with no files yet): the scan is recorded
        as skipped, with why, and the plan may be made. The rule holds either way: a plan has a scan on record."""
        return self._close_scan(ctx, "skipped", note)

    def _end_scan(self, ctx, note: str) -> dict:
        """The scan did not come back with a report (its session failed, or ended without one, twice): it is
        recorded as failed, with why, and the plan is made without it. Nobody is asked: the planner is told there
        is no report, and the person is told so where they read the plan."""
        return self._close_scan(ctx, "failed", note)

    def _scan_view(self, rid: str, section: str = "", brief: bool = False) -> dict:
        """The scan as the planner reads it: how the one that goes with its latest reading ended, and the report:
        that scan's, or, when it ended without one, the latest earlier report there is (said to be earlier).
        `brief`: no text, only how long each section is."""
        current = self._scan(rid)
        report = current if current is not None and current["status"] == "done" else self._reported(rid)
        view: dict = {"status": current["status"] if current is not None else "not_started"}
        if current is not None and current["status"] in ("skipped", "failed"):
            view["no_report_because"] = current["note"]
        if report is None:
            if current is not None and current["status"] in ("skipped", "failed"):
                view["note"] = ("There is no report of the code for this plan. Name a file, a function or a signature "
                                "in a spec only if the person gave it or you read it yourself; otherwise say the "
                                "implementer finds the place.")
            return view
        latest = self._latest_reading(rid)
        view["report_made_for"] = ("your latest reading" if latest is not None and report["reading"] == latest["n"]
                                   else "an earlier reading of yours")
        # What the person said that the reviewer was not handed: after the scan began, or while it ran.
        view["person_turns_since_it_was_made"] = self._said_since(report)
        sizes = {k: len(report[k] or "") for k in SCAN_SECTIONS}
        if brief:
            view["sections"] = sizes
        elif section:
            view["report"] = {section: report[section] or ""}
        elif sum(sizes.values()) <= PAGE_CHARS:
            view["report"] = {k: report[k] or "" for k in SCAN_SECTIONS}
        else:
            view["sections"] = sizes
            view["note"] = ("The report is too long for one result: read each of the four sections with "
                            "get_scan(section=...).")
        return view

    def _said_since(self, scan) -> int:
        """How many turns the person has said that a scan was not handed: those after the last turn there was when
        it began (a store made before that was kept: those after the reading it was made for)."""
        upto = scan["upto"]
        if upto is None:
            made_for = self._one("SELECT after_turn FROM readings WHERE n = ?", scan["reading"])
            upto = made_for["after_turn"] if made_for else 0
        return self._one("SELECT COUNT(*) AS n FROM turns WHERE requirement_id = ? AND who = 'person' AND kind = 'say' "
                         "AND n > ?", scan["requirement_id"], upto)["n"]

    def _get_scan(self, ctx, section: str = "") -> dict:
        """The reviewer's report on the code, for the planner: whole, or one section of it."""
        if section and section not in SCAN_SECTIONS:
            raise RuleError("`section` is one of " + ", ".join(SCAN_SECTIONS) + ", or empty for the whole report")
        return self._scan_view(self._req_of(ctx), section)

    # --- notes to the planner (v0.12, design 5.12) ---------------------------------------------------

    def _blocking(self, task_id: str) -> list[dict]:
        """The notes on a task the planner has not ruled on yet. An `info` note never waits for a ruling."""
        return self._all("SELECT * FROM memos WHERE task_id = ? AND status = 'open' AND kind != 'info' "
                         "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", task_id)

    def _answered_since(self, task_id: str) -> float:
        """When a person last answered a question on this task: the guards on the planner count from there."""
        return self._one("SELECT MAX(answered_at) AS t FROM decisions WHERE task_id = ? AND status = 'answered' AND "
                         "kind IS NULL AND choice NOT LIKE 'closed:%'", task_id)["t"] or 0

    def _refusals(self, task_id: str) -> int:
        """Notes of the implementer's (or the system's) the planner refused on this task since a person last
        answered on it. A refused note of the reviewer's sends nothing back, so it does not count."""
        return self._one("SELECT COUNT(*) AS n FROM memos WHERE task_id = ? AND verdict = 'refuse' AND "
                         "author != 'reviewer' AND COALESCE(topic, '') != 'stalled' AND ruled_at > ?",
                         task_id, self._answered_since(task_id))["n"]

    @staticmethod
    def _sends_back(note, verdict: str) -> bool:
        """Does this ruling send the task back to the implementer? A refused note does, unless it is the
        reviewer's (the review's own verdict stands) or about sessions that moved nothing (it is tried again
        where it was, whichever way the planner rules)."""
        return verdict == "refuse" and note["author"] != "reviewer" and note["topic"] != "stalled"

    def _must_ask(self, note) -> str | None:
        """Why the planner must ask the person before it rules on this note, or None. A limit of the system's
        that reaches the planner a second time (decision 11); a task that keeps stopping for the planner
        (MAX_NOTED). Both count from the person's last answer on the task, and an answer given after the note was
        left frees it: the planner then carries the answer out."""
        since = self._answered_since(note["task_id"])
        if note["ts"] <= since:
            return None
        task = self._task(note["task_id"])
        if task["noted_n"] > MAX_NOTED:
            return (f"this task stopped for your ruling {task['noted_n']} times and the person has not been asked "
                    "about it once")
        if note["author"] != "system" or note["topic"] not in LIMIT_TOPICS:
            return None
        if note["topic"] == "rounds":
            again = self._one("SELECT 1 FROM plan_changes WHERE task_id = ? AND kind = 'rounds' AND ts > ? AND ts < ?",
                              note["task_id"], since, note["ts"])
            return "you gave this task more rounds once already, and it used them up" if again else None
        again = self._one("SELECT 1 FROM memos WHERE task_id = ? AND topic = ? AND id != ? AND ts > ? AND ts < ? AND "
                          "(? IS NULL OR defect_id = ?)", note["task_id"], note["topic"], note["id"], since, note["ts"],
                          note["defect_id"], note["defect_id"])
        return "this is the second time it reached you" if again else None

    def _stop_for_planner(self, task, onward: str | None = None) -> None:
        """The task stops at `noted` until the planner has ruled on its notes. `onward`: where it goes if every
        note is let through (default: where it is now)."""
        if task["status"] == "noted":
            return
        if task["status"] in TERMINAL_TASK or task["status"] == "escalated":
            raise RuleError(f"task {task['id']} is `{task['status']}`")
        self.db.execute("UPDATE tasks SET status = 'noted', resume_status = ?, noted_n = noted_n + 1 WHERE id = ?",
                        (onward or task["status"], task["id"]))

    def _note(self, task, author: str, kind: str, text: str, topic: str | None = None, defect_id: str | None = None,
              session: int | None = None) -> str:
        mid = self._next_id("M", "memos")
        self.db.execute("INSERT INTO memos (id, requirement_id, task_id, author, kind, topic, defect_id, text, status, "
                        "session, ts) VALUES (?,?,?,?,?,?,?,?, 'open', ?, ?)",
                        (mid, task["requirement_id"], task["id"], author, kind, topic, defect_id, text, session,
                         time.time()))
        return mid

    def _notes_view(self, task_id: str, ruling: bool = False) -> list[dict]:
        """A task's notes and the planner's rulings on them, for everyone who works on the task: the planner's
        `reason` is how its ruling reaches the next session. `ruling`: for the planner, what binds its ruling."""
        out = []
        for m in self._all("SELECT * FROM memos WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", task_id):
            note = {"id": m["id"], "from": m["author"], "kind": m["kind"], "text": m["text"],
                    "status": "told" if m["kind"] == "info" else m["status"]}
            for key in ("topic", "defect_id", "change_id", "verdict", "reason"):
                if m[key]:
                    note[key] = m[key]
            asked = m["decision_id"] and self._one("SELECT question, choice, note, status FROM decisions WHERE id = ?",
                                                   m["decision_id"])
            if asked:  # the planner asked the person about it: their answer, verbatim, once they gave it
                note["person_asked"] = {"question": asked["question"], "answered": asked["status"] == "answered",
                                        "choice": asked["choice"], "note": asked["note"]}
            if ruling and m["status"] == "open" and m["kind"] != "info":
                why = self._must_ask(m)
                if why:
                    note["must_ask_the_person_first"] = why
            out.append(note)
        return out

    def _plan_change(self, rid: str, task_id: str | None, kind: str, what: dict, reason: str) -> None:
        """Every change the planner makes to what the person approved is kept (decision 7)."""
        self.db.execute("INSERT INTO plan_changes (requirement_id, task_id, kind, what, reason, ts) VALUES (?,?,?,?,?,?)",
                        (rid, task_id, kind, json.dumps(what, ensure_ascii=False), reason.strip(), time.time()))

    def _unreported_changes(self, rid: str) -> list[dict]:
        """What the planner changed in the plan since the last report: the next report must tell the person.
        More rounds are not a change to what they get, so they are kept but not reported."""
        last = self._one("SELECT MAX(ts) AS t FROM reports WHERE requirement_id = ?", rid)["t"] or 0
        return self._all("SELECT n, task_id AS part, kind, what, reason FROM plan_changes WHERE requirement_id = ? AND "
                         "kind != 'rounds' AND ts > ? ORDER BY n", rid, last)

    @staticmethod
    def _person_check(check) -> bool:
        """Does this check come from the person's own words: written by them, or by the planner with their quote?"""
        return check["source"] == "human" or bool(check["from_person"])

    def _new_check(self, task_id: str, text: str, source: str, quote: str | None = None) -> str:
        cid = self._next_id("C", "checks")
        self.db.execute("INSERT INTO checks (id, task_id, text, source, from_person, quote, ts) VALUES (?,?,?,?,?,?,?)",
                        (cid, task_id, text, source, int(bool(quote)), quote, time.time()))
        return cid

    def _part_checks(self, rid: str, part: dict, label: str, problems: list[str]) -> list[tuple[str, str | None]]:
        """The acceptance checks of one part of a plan, as (text, quote). A check may come with the person's own
        words it is drawn from (`checks_from_person`: objects with `text` and `quote`; such an object is taken
        among `checks` too): the store verifies the quote, and the check is then the person's, which no agent can
        drop or change later. What is wrong goes into `problems`."""
        out: list[tuple[str, str | None]] = []
        own, theirs = part.get("checks"), part.get("checks_from_person", [])
        if not isinstance(own, list) and "checks" in part or not isinstance(theirs, list):
            problems.append(f"{label}: `checks` and `checks_from_person` must be lists")
            return out
        for entry in [*(own or []), *theirs]:
            if isinstance(entry, str):
                if entry.strip():
                    out.append((entry.strip(), None))
            elif isinstance(entry, dict) and isinstance(entry.get("text"), str) and entry["text"].strip() \
                    and isinstance(entry.get("quote"), str):
                try:
                    out.append((entry["text"].strip(), self._check_quote(rid, entry["quote"])))
                except RuleError as refusal:
                    problems.append(f"{label}, the check \"{entry['text'].strip()[:40]}\": {refusal}")
            else:
                problems.append(f"{label}: a check is a sentence, or an object with `text` and `quote` (the person's "
                                "words it is drawn from, copied exactly)")
        if len(out) < 2 and not any(label in p for p in problems):
            problems.append(f"{label} needs at least two acceptance checks the reviewer can test one by one")
        return out

    def _clean_files(self, files: list[str]) -> list[str]:
        """Normalised the same way owns() normalises what it is asked about, so a listed file always matches."""
        cleaned = []
        for raw in files:
            f = (raw or "").strip()
            if not f or f.startswith("/") or ".." in f.split("/"):
                raise RuleError(f"`{raw}` is not a path inside the repository")
            directory = f.endswith("/")
            f = posixpath.normpath(f)
            if f == ".":
                raise RuleError(f"`{raw}` is not a path inside the repository: it names the whole repository; "
                                "list the files or directories the task owns")
            cleaned.append(f + "/" if directory else f)
        if len(set(cleaned)) != len(cleaned):
            raise RuleError("a file is listed twice")
        return cleaned

    def _hint_files(self, raw) -> list[str]:
        """A part's `files` as given to create_plan: a hint, so nothing here refuses the plan. Entries that are
        not paths inside the repository are dropped, as are repeats; none at all is fine."""
        hint: list[str] = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, str):
                continue
            try:
                (path,) = self._clean_files([entry])
            except RuleError:
                continue
            if path not in hint:
                hint.append(path)
        return hint

    def _open_feedback(self, rid: str) -> sqlite3.Row | None:
        """The person's send-back not yet taken in (design 5.9), with its words."""
        marks = ",".join("?" * len(OPEN_FEEDBACK))
        return self._one(f"SELECT f.*, n.text FROM feedback f JOIN notes n ON n.id = f.note_id WHERE "
                         f"f.requirement_id = ? AND f.status IN ({marks}) ORDER BY f.ts DESC LIMIT 1",
                         rid, *OPEN_FEEDBACK)

    def _integration(self, rid: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM tasks WHERE requirement_id = ? AND kind = 'integration' AND status != 'void' "
                         "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER) DESC LIMIT 1", rid)

    def _latest_change_id(self, task_id: str) -> str | None:
        row = self._one("SELECT id FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER) DESC LIMIT 1",
                        task_id)
        return row["id"] if row else None

    def _quote_of_feedback(self, fb, quote: str) -> str:
        """A quote of the person's words of this send-back, copied exactly (design 5.9)."""
        q = _norm(quote)
        if len(q) < MIN_QUOTE or q not in _norm(fb["text"]):
            raise RuleError(f"quote the person's words of this send-back, copied exactly (at least {MIN_QUOTE} "
                            "characters); do not paraphrase")
        return q

    def _intake(self, ctx) -> tuple[sqlite3.Row, sqlite3.Row]:
        """The integration task and the send-back an intake session takes in."""
        task = self._task(ctx.task_id)
        rid = task["requirement_id"]
        fb = self._open_feedback(rid)
        if fb is None or fb["status"] != "open":
            raise RuleError("no words from the person wait to be taken in" if fb is None else
                            "the person is being asked whether this is a new requirement; end your session")
        if task["kind"] != "integration":
            raise RuleError("a send-back is taken in on the task that reviews the whole")
        if task["status"] != "merged":
            raise RuleError(f"task {task['id']} is `{task['status']}`")
        return task, fb

    # --- the person --------------------------------------------------------------------------

    def _submit_requirement(self, ctx, text: str, research: bool = False) -> dict:
        """`research`: the person asks for a look at existing projects before the plan (design 5.11)."""
        if not text.strip():
            raise RuleError("a requirement needs some text")
        rid = self._next_id("R", "requirements")
        self.db.execute("INSERT INTO requirements (id, text, status, created, research) VALUES (?,?, 'draft', ?, ?)",
                        (rid, text, time.time(), int(research)))  # stored exactly as typed
        return {"requirement_id": rid, "status": "draft", "research": research}

    def _approve_plan(self, ctx) -> dict:
        """The person accepts the plan as it is shown. Nothing can be added, dropped or edited here (v0.12,
        stage 3): a person who wants something else says so (`say`), and the planner plans again with it."""
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != "awaiting_approval":
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a plan awaiting approval can be approved")
        self.db.execute("UPDATE requirements SET status = 'approved' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "approved"}

    def _say(self, ctx, text: str) -> dict:
        """A turn of the person's in the conversation, stored exactly as typed (design 5.13). Before the plan is
        approved they may speak whenever they like: to answer the planner, to add something unasked, or, with a
        plan shown, to say what they do not agree with. That plan is then voided (kept, not deleted), and the
        planner goes on from their words. After approval they speak when asked, and once the work is delivered."""
        rid = ctx.requirement_id
        req = self._requirement(rid)
        status = req["status"]
        if status == "approved":
            raise RuleError(f"the plan of {rid} is approved and the work is under way: FreeHands asks when it needs "
                            "you to decide something, and once the work is delivered you accept it or send it back "
                            "with what is wrong")
        if status == AWAITING:
            raise RuleError(f"{rid} is delivered: accept it, or send it back saying what is wrong (send_back)")
        if status in TERMINAL_REQUIREMENT:
            raise RuleError(f"requirement {rid} is finished; write what you want as a new requirement")
        if self._open_on(rid, None):
            raise RuleError(f"a question on {rid} waits for your answer; answer it first")
        if not text.strip():
            raise RuleError("say something; the planner reads exactly what you write")
        n = self._turn(rid, "person", "say", text)  # exactly as typed
        # A scan under way is left alone (design 5.14; the person's decision, 2026-12-03): it ends first, on the
        # conversation as it was when it began. Their words wait in `turns`, as every turn does, and the planner
        # reads them, and the report, once the scan is in.
        scanning = self._one("SELECT 1 FROM scans WHERE requirement_id = ? AND status = 'scanning'", rid) is not None
        voided = []
        if status == "awaiting_approval":
            # The plan shown is not the one they want. Nothing was built on it; the planner makes a new one.
            voided = [t["id"] for t in self._active_tasks(rid)]
            self.db.execute("UPDATE tasks SET status = 'void' WHERE requirement_id = ? AND status != 'void'", (rid,))
        # Their words reopen the conversation: the direction is not settled until the planner has taken them in,
        # and a "start" said earlier was about the plan that was made since.
        self.db.execute("UPDATE requirements SET status = 'draft', settled = 0, start_now = ? WHERE id = ?",
                        (0 if status == "awaiting_approval" else req["start_now"], rid))
        return {"requirement_id": rid, "status": "draft", "turn": n, "voided": voided,
                **({"scanning": True} if scanning else {})}  # the planner's turn comes once that scan is over

    def _start(self, ctx) -> dict:
        """The person says "start": stop asking, plan with what you have (design 5.13). From now until the plan
        is made the store refuses the planner's questions; the planner writes its assumptions into the plan's
        summary, and the person still approves the plan."""
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] == "awaiting_approval":
            raise RuleError(f"the plan for {rid} is there already: approve it, or say what should change")
        if req["status"] not in ("draft", TALKING):
            raise RuleError(f"requirement {rid} is `{req['status']}`; \"start\" is said before the plan is made")
        if self._open_on(rid, None):
            raise RuleError(f"a question on {rid} waits for your answer; answer it first")
        if req["start_now"]:
            raise RuleError(f"you said \"start\" on {rid} already; the plan is being made")
        n = self._turn(rid, "person", "start", "")
        self.db.execute("UPDATE requirements SET status = 'draft', start_now = 1 WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "draft", "turn": n, "start": True}

    def _restore_voided(self, note_id: str) -> None:
        """A send-back that leads to no rework here gives back the checks it voided (design 5.9, C12)."""
        self.db.execute("UPDATE checks SET status = 'active', void_quote = NULL, voided_by = NULL WHERE voided_by = ?",
                        (note_id,))

    def _accept_delivery(self, ctx, note: str = "") -> dict:
        """The person accepts what was delivered (design 5.9). The system does it for them only when
        `acceptance.auto_accept_s` is set and that long has passed."""
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != AWAITING:
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a delivery waiting for the person can be "
                            "accepted")
        if note.strip():
            self.db.execute("INSERT INTO notes (id, requirement_id, kind, text, ts) VALUES (?,?, 'accept', ?, ?)",
                            (self._next_id("N", "notes"), rid, note, time.time()))
        self.db.execute("UPDATE requirements SET status = 'delivered' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "delivered", "by": ctx.role}

    def _send_back(self, ctx, text: str) -> dict:
        """The person says what is wrong, in their own words, stored as typed; the work reopens in the same
        requirement (design 5.9). No limit on how often (C8)."""
        return self._words_on_delivery(ctx, text, reply=False)

    def _reply_delivery(self, ctx, text: str) -> dict:
        """The person answers a delivery in their own words, without saying whether they accept it (the terminal
        page, 2026-12-04). The planner reads the words, as for a send-back: if they accept the delivery it ends
        the requirement for them (`accept_for_person`); otherwise it files what they say is wrong."""
        return self._words_on_delivery(ctx, text, reply=True)

    def _words_on_delivery(self, ctx, text: str, reply: bool) -> dict:
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != AWAITING:
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a delivery waiting for you can be "
                            + ("answered" if reply else "sent back"))
        if self._integration(rid) is None:
            raise RuleError(f"{rid} was built without a plan and cannot be sent back; write what is wrong as a new "
                            "requirement")
        if not text.strip():
            raise RuleError("say what you think of it; the planner reads exactly what you write" if reply else
                            "say what is wrong; the planner reads exactly what you write")
        nid = self._next_id("N", "notes")
        now = time.time()
        self.db.execute("INSERT INTO notes (id, requirement_id, kind, text, ts) VALUES (?,?, ?, ?, ?)",
                        (nid, rid, "reply" if reply else "rework", text, now))  # exactly as typed
        self.db.execute("INSERT INTO feedback (note_id, requirement_id, status, reply, ts) VALUES (?,?, 'open', ?, ?)",
                        (nid, rid, int(reply), now))
        self.db.execute("UPDATE requirements SET status = 'approved' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "approved", "note_id": nid}

    def _accept_for_person(self, ctx, quote: str) -> dict:
        """While taking in a reply to a delivery: the person's words accept it, so the requirement ends, as if they
        had accepted it themselves. Quoting their words is required; a send-back cannot be turned into this."""
        task, fb = self._intake(ctx)
        if not fb["reply"]:
            raise RuleError("the person sent this delivery back; they did not accept it. File what they say is wrong.")
        q = self._quote_of_feedback(fb, quote)
        rid = task["requirement_id"]
        self._restore_voided(fb["note_id"])
        self.db.execute("UPDATE feedback SET status = 'accepted', reason = ? WHERE note_id = ?", (q, fb["note_id"]))
        self.db.execute("UPDATE requirements SET status = 'delivered' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "delivered", "note": "The delivery is accepted; end your session."}

    def _answer_decision(self, ctx, decision_id: str, choice: int | None, note: str = "",
                         new_check: str = "") -> dict:
        """Record a person's answer exactly as given, and put the work back in play.

        The options of a question the planner asked are words for the person to read (v0.12): the store attaches
        nothing to them. The answer goes back to the planner, who reads it and carries it out with its own
        actions. Only the system's own questions do something by themselves: stop the requirement (always
        offered), try again, and the two ways to take a send-back that may be a new requirement (design 5.9).

        `choice` None: the person wrote their own answer instead of picking an option (the terminal page). Only a
        question that can simply go on (an option of effect `resume`) takes one; the words are the `note`."""
        d = self._one("SELECT * FROM decisions WHERE id = ?", decision_id)
        if d is None:
            raise RuleError(f"no decision {decision_id}")
        if d["status"] != "open":
            raise RuleError(f"{decision_id} was already answered")
        options, effects = json.loads(d["options"]), json.loads(d["effects"])
        if choice is None:
            if not note.strip():
                raise RuleError("write your answer, or pick one of the options")
            if "resume" not in effects:
                raise RuleError("this question needs one of its options: " + " / ".join(options))
            choice = effects.index("resume")
            shown = FREE_ANSWER
        else:
            if not isinstance(choice, int) or not 0 <= choice < len(options):
                raise RuleError(f"choice must be 0..{len(options) - 1}")
            shown = options[choice]
        effect, _, target = effects[choice].partition(":")
        rid = d["requirement_id"]
        result = {"decision_id": decision_id, "choice": shown}
        added = None
        if new_check.strip():
            if not d["task_id"]:
                raise RuleError("this question is about the requirement, not a task, so a check cannot be added here")
            added = self._new_check(d["task_id"], new_check, "human")
        self.db.execute("UPDATE decisions SET status = 'answered', choice = ?, note = ?, new_check = ?, "
                        "answered_at = ? WHERE id = ?", (shown, note, added, time.time(), decision_id))
        if d["kind"] == "account":  # the pause goes with its question, whatever the answer (design 8.6)
            self._clear_pause(decision_id)
        if effect == "abort":
            result.update(requirement_status=self._abort(rid))
        elif effect in ("feedback_here", "feedback_split"):  # is a send-back a new requirement? (design 5.9, C5)
            fb = self._one("SELECT f.*, n.text FROM feedback f JOIN notes n ON n.id = f.note_id WHERE f.note_id = ?",
                           target)
            if fb is None or fb["status"] != "asked":
                raise RuleError("that send-back is no longer waiting for this answer")
            if effect == "feedback_here":
                self.db.execute("UPDATE feedback SET status = 'open', here = 1 WHERE note_id = ?", (target,))
                result.update(feedback="here")
            else:
                new = self._next_id("R", "requirements")
                self.db.execute("INSERT INTO requirements (id, text, status, created) VALUES (?,?, 'draft', ?)",
                                (new, fb["text"], time.time()))  # the person's words, verbatim
                self.db.execute("INSERT INTO follows (requirement_id, follows) VALUES (?, ?)", (new, rid))
                self.db.execute("UPDATE feedback SET status = 'split', new_requirement = ? WHERE note_id = ?",
                                (new, target))
                self._restore_voided(target)  # no rework here: the checks it voided hold again
                self.db.execute("UPDATE requirements SET status = ? WHERE id = ?", (AWAITING, rid))
                result.update(feedback="split", new_requirement=new, requirement_status=AWAITING)
        elif d["task_id"]:
            task = self._task(d["task_id"])
            status = task["status"]
            if status == "escalated":  # back to where it was; a task waiting for the planner (`noted`) stays there
                status = task["resume_status"] or "rework"
                self.db.execute("UPDATE tasks SET status = ?, resume_status = NULL WHERE id = ?", (status, task["id"]))
            # The person has heard of this task now: the count of its stops for the planner starts over.
            self.db.execute("UPDATE tasks SET noted_n = 0 WHERE id = ?", (task["id"],))
            if effect in LEGACY_EFFECTS and status not in TERMINAL_TASK:
                # A question asked before v0.12, whose options did something by themselves. Nothing is done for
                # the person behind the planner's back any more: the planner gets the answer and carries it out.
                self._note(self._task(task["id"]), "system", "ruling", topic="answer", text=(
                    "The person answered a question the system asked about this task before the planner ruled on "
                    "such things (see `human_answers`): carry their answer out. `let_through` lets the task go on."))
                self._stop_for_planner(self._task(task["id"]))
                status = "noted"
            elif effect != "resume" and effect not in LEGACY_EFFECTS:
                raise RuleError(f"unknown effect {effects[choice]}")
            result.update(task_status=status)
        elif effect != "resume":
            raise RuleError(f"effect {effects[choice]} needs a task")
        result["new_check"] = added
        return result

    def _abort(self, rid: str) -> str:
        """Stop the requirement. One that was delivered before (it has a report) is not aborted: its code is in
        main. Stopping it gives up this round of rework and accepts the last delivery (design 5.9, C7).
        Returns the requirement's new status."""
        for d in self._open_accounts(rid):
            self._clear_pause(d["id"])
        # A scheduler running sessions on this requirement sees their tokens go and cancels them (design 7.6).
        self.db.execute("UPDATE sessions SET valid = 0 WHERE requirement_id = ? AND valid = 1", (rid,))
        delivered_before = bool(self._requirement(rid)["report"]) and self._integration(rid) is not None
        if delivered_before and self._integration(rid)["status"] == "merged":
            # Nothing is being reworked (the person stopped while asked about a send-back, or the rework already
            # reached main and only its report is left): the requirement is delivered as main has it.
            for fb in self._all("SELECT note_id FROM feedback WHERE requirement_id = ? AND status IN "
                                f"({','.join('?' * len(OPEN_FEEDBACK))})", rid, *OPEN_FEEDBACK):
                self._restore_voided(fb["note_id"])
            self.db.execute("UPDATE feedback SET status = 'withdrawn' WHERE requirement_id = ? AND status IN "
                            f"({','.join('?' * len(OPEN_FEEDBACK))})", (rid, *OPEN_FEEDBACK))
            status = "delivered"
        elif delivered_before:
            integ = self._integration(rid)
            self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'human', verify_note = "
                            "'given up by a person: the last delivery was accepted' WHERE task_id = ? AND status "
                            "IN ('open', 'fixed', 'disputed')", (integ["id"],))
            # Its last accepted version is the one in main; the rework commits stay on the requirement branch.
            self.db.execute("UPDATE tasks SET status = 'merged', resume_status = NULL, conflict = NULL, ruling = 0, "
                            "pending_summary = NULL, pending_submission = NULL WHERE id = ?", (integ["id"],))
            self.db.execute("UPDATE feedback SET status = 'withdrawn' WHERE requirement_id = ? AND status IN "
                            f"({','.join('?' * len(OPEN_FEEDBACK))})", (rid, *OPEN_FEEDBACK))
            status = "delivered"
        else:
            self.db.execute("UPDATE tasks SET status = 'aborted', resume_status = NULL WHERE requirement_id = ? AND "
                            "status NOT IN ('merged', 'void', 'aborted')", (rid,))
            status = "aborted"
        self.db.execute("UPDATE requirements SET status = ? WHERE id = ?", (status, rid))
        self.db.execute("UPDATE decisions SET status = 'answered', choice = ?, answered_at = ? WHERE "
                        "requirement_id = ? AND status = 'open'",
                        (f"closed: requirement {status}", time.time(), rid))
        return status

    # --- the planner -------------------------------------------------------------------------

    def _reply(self, ctx, kind: str, text: str = "", reading: str = "", rescan: bool = True) -> dict:
        """The planner's turn in the conversation before the plan (design 5.13).

            ask      `text`, said to the person: everything the planner needs to ask, in one turn. The
                     requirement then waits for the person. Refused once the person said "start".
            settled  the direction is settled (not every detail): `reading` is what the planner understands the
                     person wants, kept as a thing of its own. A reviewer then scans the code with it (design
                     5.14), and the plan comes after. `rescan` false: the planner says the report it already
                     has still covers what the person said since; that report is kept, and no new scan is made.
                     With no report to keep, a scan is made whatever `rescan` says.
        """
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] == TALKING:
            raise RuleError("you asked already, and the person has not answered yet; end your session")
        if req["status"] != "draft":
            raise RuleError(f"requirement {rid} is `{req['status']}`; you talk with the person this way only before "
                            "the plan is made" + ("; to ask them something now, call escalate"
                                                  if req["status"] == "approved" else ""))
        if self._open_on(rid, None):
            raise RuleError("a question to a person on this requirement is still open; wait for the answer")
        if kind not in ("ask", "settled"):
            raise RuleError("`kind` must be ask or settled")
        self._heard(rid)
        if kind == "ask":
            if req["start_now"]:
                raise RuleError("the person said to start: ask nothing more before the plan. Call reply with kind "
                                "`settled` and your reading of the requirement, plan with what you have, and state "
                                "every assumption you made in the plan's summary, so they can correct it when they "
                                "read the plan")
            if not text.strip():
                raise RuleError("write `text`: what you ask the person, everything in this one turn")
            if len(text) > MAX_TURN:
                raise RuleError(f"`text` is at most {MAX_TURN} characters; ask only what would change the plan")
            n = self._turn(rid, "planner", "ask", text.strip())
            self.db.execute("UPDATE requirements SET status = ?, settled = 0 WHERE id = ?", (TALKING, rid))
            return {"status": TALKING, "turn": n,
                    "note": "The person answers now; end your session. Their answer reaches you in the next one."}
        if not reading.strip():
            raise RuleError("write `reading`: what you understand the person wants, in your own words, with every "
                            "assumption you make where they left something open")
        if len(reading) > MAX_TURN:
            raise RuleError(f"`reading` is at most {MAX_TURN} characters")
        kept = None if rescan else self._reported(rid)
        self.db.execute("INSERT INTO readings (requirement_id, text, after_turn, ts, scan) VALUES (?,?,?,?,?)",
                        (rid, reading.strip(), self._one("SELECT COALESCE(MAX(n), 0) AS n FROM turns WHERE "
                                                         "requirement_id = ?", rid)["n"], time.time(),
                         kept["n"] if kept is not None else None))
        self.db.execute("UPDATE requirements SET settled = 1 WHERE id = ?", (rid,))
        if kept is not None:
            return {"status": "draft", "direction_settled": True, "scan": "kept",
                    "note": "The plan comes next (create_plan): the scan report you have is kept."}
        return {"status": "draft", "direction_settled": True, "scan": "comes next",
                "note": "End your session. The reviewer scans the code with your reading next; the plan "
                        "(create_plan) comes after, in a session of its own."}

    def _get_requirement(self, ctx) -> dict:
        rid = ctx.requirement_id or self._req_of(ctx)
        req = dict(self._requirement(rid))
        if ctx.role == "researcher":  # the person's words and answers, the planner's focus, and nothing else
            row = self._one("SELECT * FROM research WHERE requirement_id = ?", rid)
            return {"requirement": {"id": rid, "text": req["text"]},
                    "human_answers": self._answers(rid, None, every=True),
                    "person_said": [t["text"] for t in self._all(
                        "SELECT text FROM turns WHERE requirement_id = ? AND who = 'person' AND kind = 'say' "
                        "ORDER BY n", rid)],
                    "focus": row["focus"] if row else None, "references": self._refs(rid)}
        purpose = self._one("SELECT purpose FROM sessions WHERE n = ?", ctx.session)["purpose"] if ctx.session else None
        if purpose == "scan":  # design 5.14: the conversation and the planner's reading, as stored, and nothing else
            return self._scan_brief(rid)
        plans = []
        for t in self._all("SELECT * FROM tasks WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", rid):
            plans.append({
                "task_id": t["id"], "status": t["status"], "title": t["title"], "spec": t["spec"],
                "files": json.loads(t["files"]), "kind": t["kind"],
                "depends_on": json.loads(t["depends_on"] or "[]"), "review_first": bool(t["review_first"]),
                "checks": [dict(c, from_person=self._person_check(c)) for c in self._all(
                    "SELECT id, text, source, status, from_person FROM checks WHERE task_id = ? ORDER BY "
                    "CAST(SUBSTR(id, 3) AS INTEGER)", t["id"])],
            })
        view = {
            "requirement": {"id": rid, "text": req["text"], "status": req["status"], "report": req["report"],
                            "plan_summary": req["summary"]},
            "human_notes": self._all("SELECT id, kind, text FROM notes WHERE requirement_id = ? ORDER BY ts", rid),
            "human_answers": self._answers(rid, None, every=True),
            "open_question": (lambda d: d and {"decision_id": d["id"], "question": d["question"]})(
                self._open_decision(rid)),
            "plans": plans,
        }
        row = self._one("SELECT status FROM alignments WHERE requirement_id = ?", rid)
        if row:  # design 5.10: the points raised before work started, and what the planner made of them
            view["alignment"] = {"status": row["status"], "points": self._all(
                "SELECT id, task_id AS part, kind, text, quote, check_id, status, answer FROM align_flags "
                "WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", rid), "revisions": self._all(
                "SELECT r.task_id AS part, r.n, r.old, r.new, r.flags FROM spec_revisions r JOIN tasks t ON t.id = "
                "r.task_id WHERE t.requirement_id = ? ORDER BY r.ts", rid)}
        # References come from the web: only the session that plans reads them (its prompt says they are material,
        # not instructions), and the scheduler and the person. Not the aligner, nor a ruling, report or intake.
        research = self._research_view(rid) if ctx.session is None or purpose == "plan" else None
        if research:
            view["research"] = research
        if ctx.role in ("planner", "system"):  # v0.12 (design 5.12): what was left for the planner, and what it changed
            for plan in plans:  # and which files each part changed that the plan did not name for it (names only)
                beyond = sorted({f for c in self._all("SELECT unplanned FROM changes WHERE task_id = ?", plan["task_id"])
                                 for f in json.loads(c["unplanned"])})
                if beyond:
                    plan["changed_beyond_the_plan"] = beyond
            notes = [dict(n, part=t["id"]) for t in self._all(
                "SELECT id FROM tasks WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", rid)
                for n in self._notes_view(t["id"])]
            if notes:
                view["notes"] = notes
            changes = self._all("SELECT n, task_id AS part, kind, what, reason FROM plan_changes WHERE requirement_id "
                                "= ? ORDER BY n", rid)
            if changes:
                unreported = {c["n"] for c in self._unreported_changes(rid)}
                view["plan_changes"] = [dict(c, what=json.loads(c["what"]), in_a_report=c["kind"] == "rounds"
                                             or c["n"] not in unreported) for c in changes]
        reports = self._all("SELECT n, text FROM reports WHERE requirement_id = ? ORDER BY n", rid)
        if len(reports) > 1:
            view["earlier_reports"] = [r["text"] for r in reports[:-1]]
        fb = self._open_feedback(rid)
        if fb:  # design 5.9: the person's words on the last delivery, not taken in yet
            view["person_feedback"] = {"note_id": fb["note_id"], "text": fb["text"],
                                       "decided_to_rework_here": bool(fb["here"]),
                                       "reply_to_delivery": bool(fb["reply"])}
        row = self._one("SELECT follows FROM follows WHERE requirement_id = ?", rid)
        if row:  # a new requirement split off another's send-back carries that one's context
            old = self._requirement(row["follows"])
            view["follows"] = {"id": old["id"], "text": old["text"], "plan_summary": old["summary"],
                               "report": old["report"]}
        if ctx.role in ("planner", "system") and self._one("SELECT 1 FROM scans WHERE requirement_id = ?", rid):
            view["scan"] = self._scan_view(rid, brief=True)  # design 5.14: how it ended; get_scan has the report
        # Design 5.13: what the person and FreeHands said to each other, the newest turn at the very end.
        view["conversation"] = self._conversation_view(rid)
        if ctx.role != "planner":
            del view["conversation"]["your_reading"]  # the planner's own; the system hands it on when it must
        self._read_by_planner(ctx, rid)
        return view

    def _create_task(self, ctx, title: str, spec: str, files: list[str], checks: list[str], summary: str = "") -> dict:
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "draft":
            raise RuleError(f"requirement {rid} is `{req['status']}`; tasks are created only while it is `draft`")
        if self._open_decision(rid):
            raise RuleError("a question to a person on this requirement is still open; wait for the answer")
        if self._active_tasks(rid):
            raise RuleError("this requirement already has its task; version 1 allows exactly one task per requirement")
        self._settled(rid)
        self._scanned(rid)
        self._research_first(rid)
        if not title.strip() or not spec.strip():
            raise RuleError("a task needs a title and a spec")
        if not files:
            raise RuleError("a task must name the files it expects to change")
        files = self._clean_files(files)
        checks = [c for c in checks if c and c.strip()]
        if len(checks) < 2:
            raise RuleError("a task needs at least two acceptance checks the reviewer can test one by one")
        tid = self._next_id("T", "tasks")
        self.db.execute("INSERT INTO tasks (id, requirement_id, title, spec, files, status, round_limit, summary) "
                        "VALUES (?,?,?,?,?, 'todo', ?, ?)", (tid, rid, title.strip(), spec.strip(),
                                                             json.dumps(files, ensure_ascii=False), ROUND_LIMIT,
                                                             summary.strip() or None))
        for text in checks:
            self._new_check(tid, text.strip(), "planner")
        self.db.execute("UPDATE requirements SET status = 'awaiting_approval' WHERE id = ?", (rid,))
        return {"task_id": tid, "checks": len(checks), "requirement_status": "awaiting_approval",
                "scan": self._scan(rid)["status"], "note": "A person reviews the plan before any work starts."}

    def _create_plan(self, ctx, summary: str, tasks: list[dict]) -> dict:
        """The whole plan in one call (design 5.8, 5.6): every part, its dependencies, and the explanation
        for the person. All or nothing: a refusal creates nothing and names everything to change. A part's
        `files` are optional and bind nothing (v0.12): two parts may name the same place, and what they both
        change there is merged, or resolved by a session of its own (design 7.3)."""
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "draft":
            raise RuleError(f"requirement {rid} is `{req['status']}`; a plan is made only while it is `draft`"
                            + (": you asked the person, and they have not answered yet; end your session"
                               if req["status"] == TALKING else ""))
        if self._open_on(rid, None):
            raise RuleError("a question to a person on this requirement is still open; wait for the answer")
        if self._active_tasks(rid):
            raise RuleError("this requirement already has its plan")
        self._settled(rid)
        self._scanned(rid)
        self._research_first(rid)
        problems = []
        if not summary.strip():
            problems.append("write `summary`, the plan explained to the person, who approves it from that text")
        if not tasks:
            raise RuleError("a plan needs at least one part")
        parts: dict[str, dict] = {}
        for i, t in enumerate(tasks):
            if not isinstance(t, dict):
                raise RuleError(f"part {i + 1} must be an object")
            name = str(t.get("name") or "").strip()
            label = name or f"#{i + 1}"
            if not name:
                problems.append(f"part {label} needs a `name`")
            elif name in parts:
                problems.append(f"two parts are named {name}; names must be unique in the plan")
            for key in ("title", "spec"):
                if not isinstance(t.get(key), str) or not t[key].strip():
                    problems.append(f"part {label} needs a `{key}`")
            files = self._hint_files(t.get("files"))  # optional, and never a reason to refuse (v0.12)
            checks = self._part_checks(rid, t, f"part {label}", problems)
            deps = t.get("depends_on", [])
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                problems.append(f"part {label}: `depends_on` must be a list of part names")
                deps = []
            if not isinstance(t.get("review_first", False), bool):
                problems.append(f"part {label}: `review_first` must be true or false")
            parts[name or label] = {"t": t, "files": files, "deps": [d.strip() for d in deps], "checks": checks}
        for name, p in parts.items():
            for d in p["deps"]:
                if d not in parts:
                    problems.append(f"part {name} depends on {d}, which is not a part of this plan")
                elif d == name:
                    problems.append(f"part {name} depends on itself")
        if not problems:
            found = cycle({n: p["deps"] for n, p in parts.items()})
            if found:
                problems.append("the dependencies go round in a circle: " + " -> ".join(found))
        names = list(parts)
        if problems:
            raise RuleError("the plan was not created; change these and call create_plan again: "
                            + "; ".join(dict.fromkeys(problems)))
        ids = {}
        for name in names:
            ids[name] = self._next_id("T", "tasks")
            p = parts[name]
            self.db.execute("INSERT INTO tasks (id, requirement_id, title, spec, files, status, round_limit, kind, "
                            "name, depends_on, review_first) VALUES (?,?,?,?,?, 'todo', ?, 'dev', ?, '[]', ?)",
                            (ids[name], rid, p["t"]["title"].strip(), p["t"]["spec"].strip(),
                             json.dumps(p["files"], ensure_ascii=False), ROUND_LIMIT, name,
                             int(bool(p["t"].get("review_first")))))
            for text, quote in p["checks"]:
                self._new_check(ids[name], text, "planner", quote)
        for name in names:
            self.db.execute("UPDATE tasks SET depends_on = ? WHERE id = ?",
                            (json.dumps([ids[d] for d in parts[name]["deps"]]), ids[name]))
        self.db.execute("UPDATE requirements SET status = 'awaiting_approval', summary = ? WHERE id = ?",
                        (summary.strip(), rid))
        # `scan`: how the scan this plan rests on ended (design 5.14). The page tells the person when it is `failed`.
        return {"parts": {n: ids[n] for n in names}, "requirement_status": "awaiting_approval",
                "scan": self._scan(rid)["status"], "note": "A person reviews the plan before any work starts."}

    def _create_integration(self, ctx, sha: str) -> dict:
        """When every part is merged into the requirement branch: the one task that reviews the whole and
        fixes what it finds (design 5.8). It starts in review, on the requirement branch's latest commit."""
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "approved":
            raise RuleError(f"requirement {rid} is `{req['status']}`")
        parts = self._plan_tasks(rid)
        if not parts:
            raise RuleError(f"requirement {rid} has no plan of parts")
        if self._plan_tasks(rid, "integration"):
            raise RuleError(f"requirement {rid} already has its integration task")
        left = [t["id"] for t in parts if t["status"] != "merged"]
        if left:
            raise RuleError("these parts are not merged into the requirement branch yet: " + ", ".join(left))
        if not sha.strip():
            raise RuleError("the integration task needs the requirement branch's commit")
        tid = self._next_id("T", "tasks")
        files = [f for t in parts for f in json.loads(t["files"])]
        self.db.execute("INSERT INTO tasks (id, requirement_id, title, spec, files, status, round_limit, kind, "
                        "depends_on) VALUES (?,?,?,?,?, 'in_review', ?, 'integration', ?)",
                        (tid, rid, "整体检查", "Integration of the whole plan: the parts were built separately and "
                         "merged into one branch; make them work together. You may change any file.",
                         json.dumps(files, ensure_ascii=False), ROUND_LIMIT, json.dumps([t["id"] for t in parts])))
        cid = self._next_id("CH", "changes")
        self.db.execute("INSERT INTO changes (id, task_id, sha, round, summary, author, submission, ignored) "
                        "VALUES (?,?,?, 0, 'the merged parts', 'system', ?, '[]')", (cid, tid, sha.strip(), f"{tid}.0"))
        return {"task_id": tid, "change_id": cid, "status": "in_review"}

    def _defect_since(self, defect) -> float:
        """When a defect taken from the person's send-back was filed: only their words after that can drop it."""
        rid = self._task(defect["task_id"])["requirement_id"]
        for fb in self._all("SELECT ts, defects FROM feedback WHERE requirement_id = ?", rid):
            if defect["id"] in json.loads(fb["defects"] or "[]"):
                return fb["ts"]
        return time.time()  # not found: nothing counts as later

    def _quote_to_drop(self, task, defect, quote: str) -> str:
        """The person's words a planner must quote to close a defect nobody fixed. One that comes from the
        person's own words goes only by what they said after it (rule 7 and its one exception)."""
        if defect["from_person"]:
            return self._later_quote(task["requirement_id"], quote, self._defect_since(defect), defect["id"])
        return self._check_quote(task["requirement_id"], quote)

    def _dismiss_defect(self, ctx, defect_id: str, reason: str, quote: str) -> dict:
        """While the task waits for the planner's ruling: close an open defect that goes beyond what the person
        asked for, quoting their words. (A defect the implementer left a note about is closed by ruling on that
        note.)"""
        task = self._task(ctx.task_id)
        if task["status"] != "noted":
            raise RuleError(f"task {task['id']} is `{task['status']}`; a defect is dismissed only while the task waits "
                            "for your ruling on its notes")
        defect = self._defect(task["id"], defect_id)
        if defect["status"] == "disputed":
            raise RuleError(f"the implementer left a note about {defect_id}; rule on that note with rule_note")
        if defect["status"] != "open":
            raise RuleError(f"{defect_id} is `{defect['status']}`; only an open defect can be dismissed")
        if not reason.strip():
            raise RuleError("give the reason for dismissing it")
        quote = self._quote_to_drop(task, defect, quote)
        self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'planner', ruling_note = ?, "
                        "ruling_quote = ? WHERE id = ?", (reason.strip(), quote, defect_id))
        return {"defect_id": defect_id, "status": "closed"}

    def _extend_rounds(self, ctx, reason: str) -> dict:
        """More rework rounds for this task, at any time, with the reason kept (v0.12). When the task then uses
        those up too, the person decides (see _must_ask)."""
        task = self._task(ctx.task_id)
        if task["status"] in TERMINAL_TASK:
            raise RuleError(f"task {task['id']} is `{task['status']}`")
        if not reason.strip():
            raise RuleError("give the reason for more rounds")
        limit = self._more_rounds(task, reason)
        return {"round_limit": limit, "note": "If the task uses these up too, the person decides."}

    def _more_rounds(self, task, reason: str) -> int:
        limit = max(task["round_limit"], task["round"]) + EXTRA_ROUNDS
        self.db.execute("UPDATE tasks SET ruling = 0, ruled = 1, round_limit = ? WHERE id = ?", (limit, task["id"]))
        self._plan_change(task["requirement_id"], task["id"], "rounds", {"round_limit": limit}, reason)
        return limit

    def _rule_note(self, ctx, note_id: str, verdict: str, reason: str, quote: str = "") -> dict:
        """The planner's ruling on one note (design 5.12). `let_through`: what the note says stands. `refuse`: it
        does not, and `reason` tells the implementer what to do instead. A note about a defect asks whether the
        defect should stand: let through, the defect is closed (quote the person's words); refused, the
        implementer must fix it. Once every note of the task is ruled, the task goes on (_release). To ask the
        person, the planner calls escalate instead, and rules when they have answered."""
        task = self._task(ctx.task_id)
        if task["status"] != "noted":
            raise RuleError(f"task {task['id']} is `{task['status']}`; it does not wait for a ruling on its notes")
        if self._open_on(task["requirement_id"], task["id"]):
            raise RuleError("the person is being asked about this task; end your session. You rule once they have "
                            "answered")
        note = self._one("SELECT * FROM memos WHERE id = ? AND task_id = ?", note_id, task["id"])
        if note is None:
            waiting = ", ".join(m["id"] for m in self._blocking(task["id"])) or "none"
            raise RuleError(f"{note_id} is not a note on {task['id']}; the notes waiting for your ruling are: {waiting}")
        if note["kind"] == "info":
            raise RuleError(f"{note_id} only informs you; it needs no ruling")
        if note["status"] != "open":
            raise RuleError(f"{note_id} was ruled on already")
        if verdict not in ("let_through", "refuse"):
            raise RuleError("verdict must be `let_through` or `refuse`. To ask the person, call escalate; you rule on "
                            "the note once they have answered")
        if not reason.strip():
            raise RuleError("give the reason for the ruling: the next session on this task reads it")
        ask = self._must_ask(note)
        if ask:
            raise RuleError(f"{note_id}: {ask}. The person decides now: ask them with escalate, in plain words, and end "
                            "your session. You rule on the note once they have answered")
        if self._sends_back(note, verdict) and self._refusals(task["id"]) >= MAX_REFUSALS:
            raise RuleError(f"you refused {MAX_REFUSALS} notes on this task already, and each sent it back to the "
                            "implementer. Let this one through, or ask the person with escalate")
        if note["topic"] == "rounds" and verdict == "refuse":
            raise RuleError("a note on the round limit is let through (the task gets more rounds), after you dismissed "
                            "what goes beyond the person's words with dismiss_defect, or put to the person with escalate")
        defect = self._defect(task["id"], note["defect_id"]) if note["defect_id"] else None
        kept = _norm(quote) or None
        if defect is not None and defect["status"] in ("open", "disputed"):
            if verdict == "let_through":
                kept = self._quote_to_drop(task, defect, quote)
                self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'planner', ruling_note = ?, "
                                "ruling_quote = ? WHERE id = ?", (reason.strip(), kept, defect["id"]))
            else:  # it stands; after a fix that failed twice, one more try and no more
                kept = self._check_quote(task["requirement_id"], quote) if kept else None
                fixes = MAX_FAILED_FIXES - 1 if note["topic"] == "failed_fix" else defect["failed_fixes"]
                self.db.execute("UPDATE defects SET status = 'open', ruling_note = ?, ruling_quote = ?, "
                                "failed_fixes = ? WHERE id = ?", (reason.strip(), kept, fixes, defect["id"]))
        elif kept:
            kept = self._check_quote(task["requirement_id"], quote)
        if note["topic"] == "rounds":
            self._more_rounds(task, reason)
        self.db.execute("UPDATE memos SET status = 'ruled', verdict = ?, reason = ?, quote = ?, ruled_at = ? WHERE id = ?",
                        (verdict, reason.strip(), kept, time.time(), note_id))
        left = [m["id"] for m in self._blocking(task["id"])]
        result = {"note_id": note_id, "verdict": verdict, "left": left}
        if not left:
            result["task_status"] = self._release(task["id"])
            result["note"] = "Every note is ruled; the task goes on. End your session."
        return result

    def _accept_as_is(self, ctx, reason: str, quote: str) -> dict:
        """The person said to take the work as it is, and the planner carries that out: what the review left
        open is closed, the task's notes are let through, and the task goes where a passed review takes it. Only
        on the person's own word: the planner quotes exactly what they said after the task stopped for its ruling
        (their answer to its question). Without that, nobody but the reviewer accepts work: a planner that closes
        every defect by its own rulings gets the same change reviewed again (_release)."""
        task = self._task(ctx.task_id)
        if task["status"] != "noted":
            raise RuleError(f"task {task['id']} is `{task['status']}`; it does not wait for a ruling on its notes")
        if self._open_on(task["requirement_id"], task["id"]):
            raise RuleError("the person is being asked about this task; end your session. You act once they have "
                            "answered")
        if task["conflict"]:
            raise RuleError("a merge conflict is not resolved by accepting it; rule on its note")
        if not self._latest_change_id(task["id"]):
            raise RuleError("nothing was submitted on this task yet: there is nothing to accept")
        if not reason.strip():
            raise RuleError("give the reason")
        waiting = self._blocking(task["id"])
        since = min((m["ts"] for m in waiting), default=time.time())
        q = _norm(quote)
        if len(q) < MIN_QUOTE or not any(q in words for words in self._human_words(task["requirement_id"], since=since)):
            raise RuleError("only the person can have work accepted with defects open. Quote exactly what they said "
                            f"after this task stopped for your ruling (their answer to your question; at least {MIN_QUOTE} "
                            "characters). If they have not said so, ask them with escalate.")
        closed = [d["id"] for d in self._defects(task["id"], "open", "fixed", "disputed")]
        self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'human', verify_note = ?, ruling_note = ?, "
                        "ruling_quote = ? WHERE task_id = ? AND status IN ('open', 'fixed', 'disputed')",
                        ("accepted as is by the person", reason.strip(), q, task["id"]))
        self.db.execute("UPDATE memos SET status = 'ruled', verdict = 'let_through', reason = ?, quote = ?, ruled_at = ?, "
                        "settled = 1 WHERE task_id = ? AND status = 'open' AND kind != 'info'",
                        (reason.strip(), q, time.time(), task["id"]))
        status = "developed" if task["kind"] == "dev" and not task["review_first"] else "accepted"
        self.db.execute("UPDATE tasks SET status = ?, resume_status = NULL, redo = 0 WHERE id = ?", (status, task["id"]))
        return {"status": status, "closed": closed}

    def _release(self, task_id: str) -> str:
        """Every note of the task is ruled: where it goes now.

        Let through: where it was going. Refused (a note of the implementer's or the system's): back to the
        implementer, who reads the planner's reason. That is not a rework round (decision 6: the round limit
        is about a fix the implementer and the reviewer cannot agree on); only another try at a fix that failed
        verification is one. Nothing left to fix after the planner closed every defect the review found: the
        same change is reviewed again, by a reviewer, never accepted on the planner's word."""
        task = self._task(task_id)
        batch = self._all("SELECT * FROM memos WHERE task_id = ? AND status = 'ruled' AND settled = 0", task_id)
        refused = [m for m in batch if self._sends_back(m, m["verdict"])]
        onward, redo, rnd = task["resume_status"] or "rework", task["redo"], task["round"]
        if refused:
            if onward not in ("in_progress", "rework"):
                onward = "rework"
            redo = 1
            rnd += int(any(m["topic"] == "failed_fix" for m in refused))
        elif onward == "rework" and not redo and not task["conflict"] and self._latest_change_id(task_id) and \
                not self._defects(task_id, "open", "fixed", "disputed"):
            onward = "in_review"
        self.db.execute("UPDATE tasks SET status = ?, resume_status = NULL, redo = ?, round = ? WHERE id = ?",
                        (onward, redo, rnd, task_id))
        self.db.execute("UPDATE memos SET settled = 1 WHERE task_id = ? AND status = 'ruled'", (task_id,))
        return onward

    def _write_report(self, ctx, text: str, plan_changes: str = "") -> dict:
        """`plan_changes`: what the planner changed in the plan after the person approved it, said to the person
        in plain words. Needed whenever there is such a change the person has not been told of (decision 7)."""
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] in ("delivered", AWAITING):
            raise RuleError(f"requirement {rid} is already delivered; its report is written")
        if self._open_feedback(rid):
            raise RuleError("the person's words on the last delivery are not taken in yet")
        if req["status"] != "approved":
            raise RuleError(f"requirement {rid} is `{req['status']}`; a report is written once its work is merged")
        unmerged = [t["id"] for t in self._active_tasks(rid) if t["status"] != "merged"]
        if unmerged:
            raise RuleError("these tasks are not merged yet: " + ", ".join(unmerged))
        if self._plan_tasks(rid) and not any(t["status"] == "merged" for t in self._plan_tasks(rid, "integration")):
            raise RuleError("the whole has not been reviewed and merged into main yet; the report comes after that")
        if not text.strip():
            raise RuleError("the report needs text")
        changed = self._unreported_changes(rid)
        if changed and not plan_changes.strip():
            raise RuleError(f"you changed the plan {len(changed)} time(s) after the person approved it (`plan_changes` "
                            "in get_requirement, those not yet `in_a_report`). Tell them: pass `plan_changes`, one "
                            "short plain line per change, what you changed and why")
        if plan_changes.strip():
            text = text.strip() + "\n\n" + plan_changes.strip()
        # A plan waits for the person to accept it (design 5.9); v0.1's single task ends here, as before (C10).
        status = AWAITING if self._integration(rid) is not None else "delivered"
        n = self._one("SELECT COUNT(*) AS n FROM reports WHERE requirement_id = ?", rid)["n"] + 1
        self.db.execute("INSERT INTO reports (requirement_id, n, text, ts) VALUES (?,?,?,?)",
                        (rid, n, text.strip(), time.time()))  # every report kept, not only the last
        self.db.execute("UPDATE requirements SET status = ?, report = ? WHERE id = ?", (status, text.strip(), rid))
        for d in self._open_accounts(rid):  # nothing runs on it now; nobody needs to answer for it
            self._clear_pause(d["id"])
            self.db.execute("UPDATE decisions SET status = 'answered', choice = 'closed: requirement delivered', "
                            "answered_at = ? WHERE id = ?", (time.time(), d["id"]))
        return {"requirement_id": rid, "status": status}

    def _file_feedback(self, ctx, defects: list[dict]) -> dict:
        """Turn the person's send-back into defects on the integration task, which goes back to rework (design
        5.9). The planner writes no check: `check_id` `person` stands for the person's words, which the store
        copies verbatim into one check of source `human` (C4). Each defect quotes those words. A defect may name
        any file (v0.12: the plan's files are a hint); `add_file` adds it to the hint (C6). Defects filed here
        carry `from_person`: no agent closes them on its own judgement, only by quoting what the person said
        after this send-back (design 5.12)."""
        task, fb = self._intake(ctx)
        if not defects:
            raise RuleError("file at least one defect, or call propose_new_requirement if the words ask for "
                            "something new")
        known = {c["id"] for c in self._checks_of(task)}
        files = self._task_files(task)
        person_check = fb["check_id"]
        added_files, made = [], []
        for i, d in enumerate(defects):
            if not isinstance(d, dict):
                raise RuleError(f"defect {i + 1} must be an object")
            check_id, file, summary = (str(d.get(k, "")).strip() for k in ("check_id", "file", "summary"))
            self._quote_of_feedback(fb, str(d.get("quote", "")))
            if not summary:
                raise RuleError(f"defect {i + 1}: say what is wrong and how to see it")
            add = d.get("add_file", False)
            if not isinstance(add, bool):
                raise RuleError(f"defect {i + 1}: `add_file` must be true or false")
            if not file:
                raise RuleError(f"defect {i + 1}: name the file the problem is in")
            if add and not owns(files, file):
                file = self._clean_files([file])[0]
                if file.endswith("/"):
                    raise RuleError(f"defect {i + 1}: name one file, not a directory")
                files.append(file)
                added_files.append(file)
            if check_id == "person":
                if person_check is None:  # verbatim, never the planner's words
                    person_check = self._new_check(task["id"], fb["text"], "human")
                check_id = person_check
            elif check_id not in known and check_id != person_check:
                raise RuleError(f"defect {i + 1}: {check_id} is not an acceptance check of {task['id']}; cite one, or "
                                "`person` for the person's own words.")
            did = self._next_id("D", "defects")
            self.db.execute("INSERT INTO defects (id, task_id, change_id, check_id, file, summary, status, from_person) "
                            "VALUES (?,?,?,?,?,?, 'open', 1)", (did, task["id"], self._latest_change_id(task["id"]),
                                                                 check_id, file, summary))
            made.append(did)
        if added_files:
            own = json.loads(task["files"])
            self.db.execute("UPDATE tasks SET files = ? WHERE id = ?",
                            (json.dumps(own + [f for f in added_files if f not in own], ensure_ascii=False), task["id"]))
        rnd = task["round"] + 1
        limit = rnd + EXTRA_ROUNDS  # a fresh allowance per send-back, and the planner may rule once again
        self.db.execute("UPDATE tasks SET status = 'rework', round = ?, round_limit = ?, ruling = 0, ruled = 0 "
                        "WHERE id = ?", (rnd, limit, task["id"]))
        self.db.execute("UPDATE feedback SET status = 'filed', check_id = ?, defects = ? WHERE note_id = ?",
                        (person_check, json.dumps(made), fb["note_id"]))
        return {"defects": made, "person_check": person_check, "files_added": added_files, "round": rnd,
                "round_limit": limit}

    def _propose_new_requirement(self, ctx, reason: str) -> dict:
        """The planner thinks the send-back asks for something new. It does not split it off itself (C5): the
        person chooses, in a question on the requirement, between reworking here and a new requirement."""
        task, fb = self._intake(ctx)
        if fb["here"]:
            raise RuleError("the person already chose to have this reworked here; file the defects")
        if not reason.strip():
            raise RuleError("say in one sentence why this is a new requirement")
        rid = task["requirement_id"]
        did = self._raise_decision(rid, None, ctx.actor,
                                   "你刚才说的，看起来是一项新的要求，而不是这次交付哪里没做好。要怎么处理？",
                                   ["就在这条里改", "作为一条新需求，另外做"],
                                   [f"feedback_here:{fb['note_id']}", f"feedback_split:{fb['note_id']}"],
                                   detail=f"规划者的理由：{reason.strip()}")
        self.db.execute("UPDATE feedback SET status = 'asked', reason = ? WHERE note_id = ?",
                        (reason.strip(), fb["note_id"]))
        return {"decision_id": did, "note": "The person decides now; end your session."}

    def _void_check(self, ctx, check_id: str, quote: str) -> dict:
        """While taking in a send-back: drop a check the person's words now contradict (C12), quoting
        those words. Then file the defects; the person's words become the check that replaces it."""
        task, fb = self._intake(ctx)
        if check_id not in {c["id"] for c in self._checks_of(task)}:
            raise RuleError(f"{check_id} is not an active acceptance check of {task['id']}")
        q = self._quote_of_feedback(fb, quote)
        self.db.execute("UPDATE checks SET status = 'void', void_quote = ?, voided_by = ? WHERE id = ?",
                        (q, fb["note_id"], check_id))
        return {"check_id": check_id, "status": "void",
                "note": "Now file the defects with file_feedback, citing `person` for the person's words."}

    # --- before work starts: the aligner and the planner (direction 2, design 5.10) ---------------------

    def _alignment_under_way(self, rid: str) -> bool:
        row = self._one("SELECT status FROM alignments WHERE requirement_id = ?", rid)
        return bool(row) and row["status"] in ALIGNING

    def _alignment(self, ctx, *statuses: str) -> sqlite3.Row:
        rid = self._req_of(ctx)
        row = self._one("SELECT * FROM alignments WHERE requirement_id = ?", rid)
        if row is None or row["status"] not in statuses:
            raise RuleError("the plan is not being checked now" if row is None or row["status"] not in ALIGNING else
                            f"this step of the check is over (it is `{row['status']}`); end your session")
        return row

    def _part(self, rid: str, part: str) -> sqlite3.Row:
        task = self._one("SELECT * FROM tasks WHERE id = ? AND requirement_id = ? AND kind = 'dev' AND status != 'void'",
                         part, rid)
        if task is None:
            raise RuleError(f"{part} is not a part of this plan; the parts are: "
                            + ", ".join(t["id"] for t in self._plan_tasks(rid)))
        return task

    def _begin_alignment(self, ctx) -> dict:
        rid = self._req_of(ctx)
        if self._requirement(rid)["status"] != "approved":
            raise RuleError(f"requirement {rid} is not approved")
        parts = self._plan_tasks(rid)
        if not parts:
            raise RuleError(f"requirement {rid} has no plan of parts")
        if any(t["status"] != "todo" for t in parts):
            raise RuleError(f"work on {rid} has started; it is too late to check the plan")
        if self._one("SELECT 1 FROM alignments WHERE requirement_id = ?", rid):
            raise RuleError(f"{rid}'s plan was checked already")
        self.db.execute("INSERT INTO alignments (requirement_id, status, started) VALUES (?, 'aligning', ?)",
                        (rid, time.time()))
        return {"requirement_id": rid, "status": "aligning"}

    def _flag_issue(self, ctx, part: str, kind: str, text: str, quote: str = "", check_id: str = "") -> dict:
        """The aligner's opinion on one part: a conflict (quote the spec) or an ambiguity. It binds nobody."""
        self._alignment(ctx, "aligning")
        rid = self._req_of(ctx)
        task = self._part(rid, part)
        if kind not in ("conflict", "ambiguity"):
            raise RuleError("`kind` must be `conflict` or `ambiguity`")
        if not text.strip():
            raise RuleError("say what is wrong and what a user would see")
        q = _norm(quote)
        if q:
            if len(q) < MIN_QUOTE or q not in _norm(task["spec"]):
                raise RuleError(f"the quote must be copied exactly from {part}'s spec (at least {MIN_QUOTE} characters)")
        elif kind == "conflict":
            raise RuleError("a conflict quotes the words of the spec it is about, copied exactly")
        for f in self._all("SELECT kind, text, quote FROM align_flags WHERE requirement_id = ? AND task_id = ?", rid, part):
            if (q and _norm(f["quote"] or "") == q and f["kind"] == kind) or _norm(f["text"]) == _norm(text):
                raise RuleError("this point is raised already (see `alignment.points`); raise only new ones")
        if check_id and check_id not in {c["id"] for c in self._checks_of(task)}:
            raise RuleError(f"{check_id} is not an acceptance check of {part}")
        if self._one("SELECT COUNT(*) AS n FROM align_flags WHERE requirement_id = ?", rid)["n"] >= MAX_FLAGS:
            raise RuleError(f"at most {MAX_FLAGS} points; keep the ones that would make the code wrong")
        fid = self._next_id("F", "align_flags")
        self.db.execute("INSERT INTO align_flags (id, requirement_id, task_id, kind, text, quote, check_id, status, ts) "
                        "VALUES (?,?,?,?,?,?,?, 'open', ?)", (fid, rid, part, kind, text.strip(), quote.strip() or None,
                                                              check_id or None, time.time()))
        return {"flag_id": fid}

    def _finish_alignment(self, ctx) -> dict:
        self._alignment(ctx, "aligning")
        rid = self._req_of(ctx)
        flags = self._one("SELECT COUNT(*) AS n FROM align_flags WHERE requirement_id = ?", rid)["n"]
        status = "settling" if flags else "done"
        self.db.execute("UPDATE alignments SET status = ?, ended = CASE WHEN ? = 'done' THEN ? ELSE ended END "
                        "WHERE requirement_id = ?", (status, status, time.time(), rid))
        return {"status": status, "points": flags, "note": "End your session."}

    def _revise_spec(self, ctx, part: str, old: str, new: str, flags: list[str] | None = None,
                     reason: str = "") -> dict:
        """The planner changes one part's spec: an exact replacement, recorded with what it replaced. At any
        time once the person approved the plan, and with no limit on how much (v0.12, D14): while an aligner's
        points are being settled (`flags`: the points this answers), or later, with a `reason`."""
        rid = self._req_of(ctx)
        if self._requirement(rid)["status"] != "approved":
            raise RuleError(f"requirement {rid} is `{self._requirement(rid)['status']}`; a spec is revised once the "
                            "person approved the plan, while its work is under way")
        row = self._one("SELECT status FROM alignments WHERE requirement_id = ?", rid)
        if row and row["status"] == "aligning":
            raise RuleError("the plan is being checked now; wait for the points it raises")
        task = self._spec_task(rid, part)
        spec = task["spec"]
        if not old:
            raise RuleError("`old` is the exact text to replace")
        count = spec.count(old)
        if count != 1:
            raise RuleError(f"`old` must appear exactly once in {part}'s spec; it appears {count} times. Copy it exactly, "
                            "with enough around it to be unique.")
        revised = spec.replace(old, new)
        if not revised.strip():
            raise RuleError("the spec cannot be left empty")
        ids = list(dict.fromkeys(flags or []))
        if not ids and not reason.strip():
            raise RuleError("say why: `reason`, one sentence, or `flags`, the points (ids like F-1) this revision answers")
        for fid in ids:
            if not self._one("SELECT 1 FROM align_flags WHERE id = ? AND requirement_id = ? AND task_id = ?", fid, rid,
                             part):
                raise RuleError(f"{fid} is not a point raised on {part}")
        n = self._one("SELECT COUNT(*) AS n FROM spec_revisions WHERE task_id = ?", part)["n"] + 1
        self.db.execute("INSERT INTO spec_revisions (task_id, n, old, new, flags, ts, reason) VALUES (?,?,?,?,?,?,?)",
                        (part, n, old, new, json.dumps(ids), time.time(), reason.strip() or None))
        self.db.execute("UPDATE tasks SET spec = ? WHERE id = ?", (revised, part))
        if not (row and row["status"] == "settling" and ids):  # the plan check's own revisions are its record (5.10)
            self._plan_change(rid, part, "spec", {"revision": n}, reason.strip() or "answers " + ", ".join(ids))
        return {"part": part, "revision": n}

    def _spec_task(self, rid: str, part: str) -> sqlite3.Row:
        """A task whose spec the planner wrote: a part of the plan, or v0.1's single task."""
        task = self._one("SELECT * FROM tasks WHERE id = ? AND requirement_id = ? AND (kind = 'dev' OR kind IS NULL) AND "
                         "status NOT IN ('void', 'aborted')", part, rid)
        if task is None:
            raise RuleError(f"{part} is not a part of this plan; the parts are: " + ", ".join(
                t["id"] for t in self._active_tasks(rid) if t["kind"] != "integration"))
        return task

    def _review_again(self, task_id: str) -> None:
        """A task's checks changed after it was reviewed and before it went on: it is reviewed against them."""
        self.db.execute("UPDATE tasks SET status = 'in_review' WHERE id = ? AND status = 'accepted'", (task_id,))
        self.db.execute("UPDATE tasks SET resume_status = 'in_review' WHERE id = ? AND status = 'noted' AND "
                        "resume_status = 'accepted'", (task_id,))

    def _set_check(self, ctx, op: str, reason: str, check_id: str = "", part: str = "", text: str = "",
                   quote: str = "") -> dict:
        """The planner changes the checks of a plan the person approved (v0.12, D5), with the reason kept:

            add      a new check on `part` (with `quote`, the person's words it is drawn from, it is theirs)
            change   the text of a check the planner wrote
            move     a check the planner wrote, to `part`
            drop     a check the planner wrote
            replace  a check that comes from the person's own words, by `text`, quoting the person's LATER words
                     exactly; the old check is kept, marked `replaced`

        No agent drops, changes or moves a check that comes from the person's own words; `replace` is the one
        exception. A part keeps at least two checks. A task already reviewed, and not yet gone on, is reviewed
        again against the changed checks."""
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "approved":
            raise RuleError(f"requirement {rid} is `{req['status']}`; its checks are changed only while its work is "
                            "under way")
        if op not in ("add", "change", "move", "drop", "replace"):
            raise RuleError("`op` must be add, change, move, drop or replace")
        if not reason.strip():
            raise RuleError("give the reason: every change to the plan is kept, and the person is told of it")
        text = text.strip()
        active = {t["id"]: t for t in self._active_tasks(rid) if t["status"] != "aborted"}

        def target() -> dict:
            if part not in active:
                raise RuleError(f"{part or '(no part)'} is not a task of this plan; its tasks are: " + ", ".join(active))
            return active[part]

        def check() -> sqlite3.Row:
            row = self._one("SELECT * FROM checks WHERE id = ? AND status = 'active'", check_id)
            if row is None or row["task_id"] not in active:
                raise RuleError(f"{check_id or '(no check)'} is not an active check of this plan")
            return row

        def keeps_two(task_id: str) -> None:
            n = self._one("SELECT COUNT(*) AS n FROM checks WHERE task_id = ? AND status = 'active'", task_id)["n"]
            if active[task_id]["kind"] != "integration" and n < 2:
                raise RuleError(f"{task_id} would be left with {n} acceptance check(s); it needs at least two")

        def planners_own(row, verb: str) -> None:
            if self._person_check(row):
                raise RuleError(f"{row['id']} comes from the person's own words: no agent can {verb} it. If the person "
                                "has since said something else, use `replace` and quote those later words exactly; "
                                "if not, ask them with escalate.")

        touched, made = [], None
        if op == "add":
            task = target()
            if not text:
                raise RuleError("an added check needs `text`: one observable behaviour")
            made = self._new_check(task["id"], text, "planner", self._check_quote(rid, quote) if quote.strip() else None)
            touched = [task["id"]]
        elif op == "change":
            row = check()
            planners_own(row, "change")
            if not text:
                raise RuleError("a changed check needs `text`; use `drop` to remove it")
            self.db.execute("UPDATE checks SET text = ? WHERE id = ?", (text, row["id"]))
            touched = [row["task_id"]]
        elif op == "move":
            row, task = check(), target()
            planners_own(row, "move")
            if task["id"] == row["task_id"]:
                raise RuleError(f"{row['id']} is on {part} already")
            self.db.execute("UPDATE checks SET task_id = ? WHERE id = ?", (task["id"], row["id"]))
            keeps_two(row["task_id"])
            touched = [task["id"]]
        elif op == "drop":
            row = check()
            planners_own(row, "drop")
            self.db.execute("UPDATE checks SET status = 'dropped' WHERE id = ?", (row["id"],))
            keeps_two(row["task_id"])
        else:  # replace
            row = check()
            if not self._person_check(row):
                raise RuleError(f"{row['id']} is a check you wrote: use `change`")
            if not text:
                raise RuleError("`text` is the check that takes its place")
            since = row["ts"] if row["ts"] is not None else req["created"]
            later = self._later_quote(rid, quote, since, row["id"])
            made = self._new_check(target()["id"] if part else row["task_id"], text, "planner", later)
            self.db.execute("UPDATE checks SET status = 'replaced', void_quote = ?, replaced_by = ? WHERE id = ?",
                            (later, made, row["id"]))
            touched = [self._one("SELECT task_id FROM checks WHERE id = ?", made)["task_id"]]
        integ = self._integration(rid)
        for tid in touched + ([integ["id"]] if integ and touched else []):
            self._review_again(tid)
        what = {k: v for k, v in (("op", op), ("check_id", check_id), ("part", part), ("text", text), ("made", made))
                if v}
        self._plan_change(rid, touched[0] if touched else None, "check", what, reason)
        return {"op": op, "check_id": made or check_id}

    def _amend_plan(self, ctx, reason: str, add: list[dict] | None = None, void: list[str] | None = None,
                    depends: list[dict] | None = None) -> dict:
        """The planner changes the plan the person approved (v0.12, D4), all or nothing, with the reason kept:

            add      new parts, shaped as in create_plan; `depends_on` names parts by id, or new parts by name
            void     parts not yet started; or a part stopped for a ruling with a merge conflict nobody resolved
                     (decision 19: void it, and add a part that does its work after the other side is in)
            depends  new dependencies for parts not yet started: [{"part": id, "depends_on": [ids or new names]}]

        Work already merged into the requirement branch is not taken back: a later part, or the review of the
        whole, changes it. Once the whole is under review the plan is closed; what is missing becomes a check."""
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "approved":
            raise RuleError(f"requirement {rid} is `{req['status']}`; a plan is amended only while its work is under way")
        parts = self._plan_tasks(rid)
        if not parts:
            raise RuleError("this requirement has one task and no plan of parts to amend")
        if self._plan_tasks(rid, "integration"):
            raise RuleError("every part is in and the whole is under review: the plan is closed. What is missing "
                            "becomes a check on the whole (set_check); whoever fixes the whole may change any file")
        if self._alignment_under_way(rid):
            raise RuleError("the plan is being checked before work starts; amend it after that")
        if not reason.strip():
            raise RuleError("give the reason: every change to the plan is kept, and the person is told of it")
        add, void = add or [], list(dict.fromkeys(void or []))
        if not (add or void or depends):
            raise RuleError("nothing to change: give `add`, `void` or `depends`")
        given, depends = depends or [], {}
        for i, entry in enumerate(given):
            deps = entry.get("depends_on") if isinstance(entry, dict) else None
            if not isinstance(entry, dict) or not isinstance(entry.get("part"), str) or not isinstance(deps, list) \
                    or not all(isinstance(d, str) for d in deps):
                raise RuleError(f"`depends` entry {i + 1} must be an object with `part` (a part's id) and `depends_on` "
                                "(a list of part ids or new parts' names)")
            depends[entry["part"].strip()] = deps
        by_id = {t["id"]: t for t in parts}
        problems = []
        for tid in void:
            t = by_id.get(tid)
            if t is None:
                problems.append(f"{tid} is not a part of this plan")
            elif t["status"] != "todo" and not (t["status"] == "noted" and t["conflict"]):
                problems.append(f"{tid} is `{t['status']}`: only a part not yet started is voided (or one stopped for "
                                "your ruling with a merge conflict nobody resolved)")
        new: dict[str, dict] = {}
        for i, t in enumerate(add):
            if not isinstance(t, dict):
                raise RuleError(f"new part {i + 1} must be an object")
            name = str(t.get("name") or "").strip()
            label = name or f"#{i + 1}"
            if not name:
                problems.append(f"new part {label} needs a `name`")
            elif name in new or name in by_id:
                problems.append(f"the name {name} is taken; names must be unique in the plan")
            for key in ("title", "spec"):
                if not isinstance(t.get(key), str) or not t[key].strip():
                    problems.append(f"new part {label} needs a `{key}`")
            checks = self._part_checks(rid, t, f"new part {label}", problems)
            deps = t.get("depends_on", [])
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                problems.append(f"new part {label}: `depends_on` must be a list of part ids or new parts' names")
                deps = []
            if not isinstance(t.get("review_first", False), bool):
                problems.append(f"new part {label}: `review_first` must be true or false")
            new[name or label] = {"t": t, "deps": [d.strip() for d in deps], "checks": checks}
        for tid in depends:
            t = by_id.get(tid)
            if t is None:
                problems.append(f"{tid} is not a part of this plan")
            elif t["status"] != "todo":
                problems.append(f"{tid} is `{t['status']}`: only a part not yet started gets new dependencies")
        graph = {tid: [d.strip() for d in depends[tid]] if tid in depends else json.loads(t["depends_on"] or "[]")
                 for tid, t in by_id.items() if tid not in void}
        graph.update({name: p["deps"] for name, p in new.items()})
        for node, deps in graph.items():
            for d in deps:
                if d == node:
                    problems.append(f"{node} depends on itself")
                elif d in void:
                    problems.append(f"{node} depends on {d}, which this call voids: give {node} new dependencies too")
                elif d not in graph:
                    problems.append(f"{node} depends on {d}, which is not a part of this plan")
        if not problems:
            found = cycle(graph)
            if found:
                problems.append("the dependencies go round in a circle: " + " -> ".join(found))
            if not any(tid in graph for tid in by_id) and not new:
                problems.append("the plan would be left with no part")
        if problems:
            raise RuleError("the plan was not changed; change these and call amend_plan again: "
                            + "; ".join(dict.fromkeys(problems)))
        for tid in void:
            self.db.execute("UPDATE tasks SET status = 'void', resume_status = NULL, pending_summary = NULL, "
                            "pending_submission = NULL WHERE id = ?", (tid,))
            self.db.execute("UPDATE memos SET status = 'ruled', verdict = 'void', reason = ?, settled = 1, ruled_at = ? "
                            "WHERE task_id = ? AND status = 'open' AND kind != 'info'", (reason.strip(), time.time(), tid))
            self.db.execute("UPDATE sessions SET valid = 0 WHERE task_id = ? AND valid = 1 AND n != ?",
                            (tid, ctx.session or -1))
        ids = {}
        for name, p in new.items():
            ids[name] = self._next_id("T", "tasks")
            self.db.execute("INSERT INTO tasks (id, requirement_id, title, spec, files, status, round_limit, kind, "
                            "name, depends_on, review_first) VALUES (?,?,?,?,?, 'todo', ?, 'dev', ?, '[]', ?)",
                            (ids[name], rid, p["t"]["title"].strip(), p["t"]["spec"].strip(),
                             json.dumps(self._hint_files(p["t"].get("files")), ensure_ascii=False), ROUND_LIMIT, name,
                             int(bool(p["t"].get("review_first")))))
            for text, quote in p["checks"]:
                self._new_check(ids[name], text, "planner", quote)
        for node, deps in graph.items():
            if node in new or node in depends:
                self.db.execute("UPDATE tasks SET depends_on = ? WHERE id = ?",
                                (json.dumps([ids.get(d, d) for d in deps]), ids.get(node, node)))
        changed = {tid: [ids.get(d, d) for d in graph[tid]] for tid in depends}
        self._plan_change(rid, None, "plan", {"added": ids, "voided": void, "depends": changed}, reason)
        return {"added": ids, "voided": void, "depends": changed}

    def _answer_flag(self, ctx, flag_id: str, adopt: bool, note: str) -> dict:
        self._alignment(ctx, "settling")
        rid = self._req_of(ctx)
        flag = self._one("SELECT * FROM align_flags WHERE id = ? AND requirement_id = ?", flag_id, rid)
        if flag is None:
            raise RuleError(f"{flag_id} is not a point raised on this plan")
        if flag["status"] != "open":
            raise RuleError(f"{flag_id} was answered already")
        if not note.strip():
            raise RuleError("say in one sentence what you changed, or why you keep the spec as it is")
        if adopt and not any(flag_id in json.loads(r["flags"]) for r in self._all(
                "SELECT flags FROM spec_revisions WHERE task_id = ?", flag["task_id"])):
            raise RuleError(f"to adopt {flag_id}, first revise the spec for it with revise_spec (listing {flag_id} in "
                            "`flags`); otherwise answer with `adopt` false")
        self.db.execute("UPDATE align_flags SET status = ?, answer = ? WHERE id = ?",
                        ("adopted" if adopt else "kept", note.strip(), flag_id))
        left = self._one("SELECT COUNT(*) AS n FROM align_flags WHERE requirement_id = ? AND status = 'open'", rid)["n"]
        if not left:
            self.db.execute("UPDATE alignments SET status = 'done', ended = ? WHERE requirement_id = ?", (time.time(), rid))
        return {"flag_id": flag_id, "status": "adopted" if adopt else "kept", "left": left}

    def _end_alignment(self, ctx, note: str) -> dict:
        """A session of the check did not end as it should: the check failed, and work starts on the specs as
        they are (design 5.10). Points nobody answered are kept as unanswered."""
        rid = self._req_of(ctx)
        row = self._one("SELECT * FROM alignments WHERE requirement_id = ?", rid)
        if row is None or row["status"] not in ALIGNING:
            raise RuleError(f"{rid}'s plan is not being checked")
        self.db.execute("UPDATE align_flags SET status = 'unanswered' WHERE requirement_id = ? AND status = 'open'", (rid,))
        self.db.execute("UPDATE alignments SET status = 'failed', ended = ?, note = ? WHERE requirement_id = ?",
                        (time.time(), note[:500], rid))
        return {"requirement_id": rid, "status": "failed"}

    # --- before the plan: the researcher (direction 5, design 5.11) -------------------------------

    def _refs(self, rid: str) -> list[dict]:
        return self._all("SELECT id, url, name, what, borrow, detail, license, last_activity, stars FROM refs "
                         "WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER)", rid)

    def _research_view(self, rid: str) -> dict | None:
        """What the planner reads of the research: whether the person asked for it, how far it is, and the
        references. None when the person did not ask for it."""
        if not self._requirement(rid)["research"]:
            return None
        row = self._one("SELECT * FROM research WHERE requirement_id = ?", rid)
        return {"requested_by_person": True, "status": row["status"] if row else "not_started",
                "focus": row["focus"] if row else None, "note": row["note"] if row else None,
                "references": self._refs(rid)}

    def _research_first(self, rid: str) -> None:
        """A plan waits for the research the person asked for; a research that failed lets it go ahead."""
        if not self._requirement(rid)["research"]:
            return
        row = self._one("SELECT status FROM research WHERE requirement_id = ?", rid)
        if row is None:
            raise RuleError("the person asked to look for existing projects before the plan: call request_research "
                            "with one sentence of focus, and end your session. You plan once the research is in.")
        if row["status"] == "researching":
            raise RuleError("the research is under way; end your session, you plan once it is in")

    def _request_research(self, ctx, focus: str = "") -> dict:
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "draft":
            raise RuleError(f"requirement {rid} is `{req['status']}`; research comes before the plan")
        if not req["research"]:
            raise RuleError("the person did not ask for research on this requirement; make the plan")
        if self._open_on(rid, None):
            raise RuleError("a question to a person on this requirement is still open; wait for the answer")
        self._settled(rid)
        if self._one("SELECT 1 FROM research WHERE requirement_id = ?", rid):
            raise RuleError("the research was asked for already (see `research` in get_requirement); there is one "
                            "per requirement")
        if len(focus) > MAX_FOCUS:
            raise RuleError(f"`focus` is one sentence, at most {MAX_FOCUS} characters")
        self.db.execute("INSERT INTO research (requirement_id, status, focus, started) VALUES (?, 'researching', ?, ?)",
                        (rid, focus.strip() or None, time.time()))
        return {"status": "researching", "note": "End your session now. You plan once the research is in."}

    def _researching(self, rid: str) -> None:
        row = self._one("SELECT status FROM research WHERE requirement_id = ?", rid)
        if row is None or row["status"] != "researching":
            raise RuleError("the research is over; end your session")

    def _add_reference(self, ctx, url: str, name: str, what: str, borrow: str, detail: str, license: str,
                       last_activity: str, stars: int | None = None) -> dict:
        """One existing project or library the planner could borrow from. Code may be taken, or a package
        added, only under a permissive licence (E3)."""
        rid = self._req_of(ctx)
        self._researching(rid)
        args = {"url": url, "name": name, "what": what, "detail": detail, "license": license,
                "last_activity": last_activity}
        problems = [f"`{k}` is longer than {n} characters" for k, n in REF_LIMITS.items() if len(args[k]) > n]
        problems += [f"`{k}` is empty" for k in ("name", "what", "detail", "license", "last_activity")
                     if not args[k].strip()]
        if not re.match(r"^https://[^\s/]+\.[^\s]+$", url.strip()):
            problems.append("`url` must be an https link to the page you opened")
        if borrow not in BORROW:
            problems.append("`borrow` must be one of " + ", ".join(BORROW))
        elif borrow in ("code", "library") and not permissive(license):
            problems.append(f"code is copied, or a package added, only under a permissive licence (MIT, BSD, "
                            f"Apache-2.0, ISC and the like); `{license.strip()}` is not one. Record it as `structure` "
                            "or `edge_cases` to borrow only the ideas")
        if stars is not None and not 0 <= stars <= MAX_STARS:
            problems.append(f"`stars` is the star count the page shows, 0 to {MAX_STARS}")
        n = self._one("SELECT COUNT(*) AS n FROM refs WHERE requirement_id = ?", rid)["n"]
        if n >= MAX_REFS:
            problems.append(f"at most {MAX_REFS} references; call finish_research")
        if self._one("SELECT 1 FROM refs WHERE requirement_id = ? AND url = ?", rid, url.strip()):
            problems.append("this link is recorded already")
        if problems:
            raise RuleError("; ".join(problems))
        ref_id = self._next_id("RF", "refs")
        self.db.execute("INSERT INTO refs (id, requirement_id, url, name, what, borrow, detail, license, last_activity, "
                        "stars, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (ref_id, rid, url.strip(), name.strip(), what.strip(), borrow, detail.strip(), license.strip(),
                         last_activity.strip(), stars, time.time()))
        return {"reference_id": ref_id, "left": MAX_REFS - n - 1}

    def _finish_research(self, ctx, note: str) -> dict:
        rid = self._req_of(ctx)
        self._researching(rid)
        if len(note) > MAX_RESEARCH_NOTE:
            raise RuleError(f"`note` is one or two sentences, at most {MAX_RESEARCH_NOTE} characters")
        refs = self._one("SELECT COUNT(*) AS n FROM refs WHERE requirement_id = ?", rid)["n"]
        if not refs and not note.strip():
            raise RuleError("with no references, say in `note` why nothing fits")
        self.db.execute("UPDATE research SET status = 'done', ended = ?, note = ? WHERE requirement_id = ?",
                        (time.time(), note.strip() or None, rid))
        return {"status": "done", "references": refs, "note": "End your session."}

    def _end_research(self, ctx, note: str, discard: bool = False) -> dict:
        """The researcher's session did not end as it should (failed, cut off at its time limit): the planner
        plans with whatever was recorded, or from nothing (design 5.11). `discard`: a session that reached past
        web search may have been steered by a page, so nothing it recorded is kept."""
        rid = self._req_of(ctx)
        row = self._one("SELECT status FROM research WHERE requirement_id = ?", rid)
        if row is None or row["status"] != "researching":
            raise RuleError(f"{rid} is not being researched")
        if discard:
            self.db.execute("DELETE FROM refs WHERE requirement_id = ?", (rid,))
        self.db.execute("UPDATE research SET status = 'failed', ended = ?, note = ? WHERE requirement_id = ?",
                        (time.time(), note[:500], rid))
        return {"requirement_id": rid, "status": "failed"}

    # --- everyone who works on a task ----------------------------------------------------------

    def _answers(self, rid: str, task_id: str | None, every: bool = False) -> list[dict]:
        """A person's answers, verbatim. A task sees those on itself and on its requirement."""
        return self._all("SELECT id AS decision_id, task_id, question, choice, note FROM decisions WHERE "
                         "requirement_id = ? AND status = 'answered' AND choice NOT LIKE 'closed:%' AND kind IS NULL AND "
                         "(? OR task_id IS NULL OR task_id = ?) ORDER BY answered_at", rid, int(every), task_id)

    def _get_task(self, ctx) -> dict:
        task = dict(self._task(ctx.task_id))
        req = self._requirement(task["requirement_id"])
        latest = self._one("SELECT id, sha, round, summary, ignored, unplanned FROM changes WHERE task_id = ? "
                           "ORDER BY CAST(SUBSTR(id, 4) AS INTEGER) DESC LIMIT 1", task["id"])
        latest = dict(latest) if latest else None
        if latest:  # not committed (caches, logs, big new files); committed, though the plan did not name them
            latest["ignored_paths"] = json.loads(latest.pop("ignored"))
            latest["unplanned_paths"] = json.loads(latest.pop("unplanned"))
        # Short and decisive first, the long spec last: a harness that cuts a long tool result down to its
        # beginning and end (agy keeps a preview of both) still shows the person's words and every check.
        view = {
            "requirement": {"id": req["id"], "text": req["text"]},
            "acceptance_checks": self._checks_of(task),
            # The integration task may rewrite every part: it sees what the person answered on each of them.
            "human_answers": self._answers(req["id"], task["id"], every=task["kind"] == "integration"),
            # What the person and the planner said before the plan (design 5.13): the person's turns are their
            # own words, as the requirement text is.
            "conversation": [{"who": t["who"], "text": t["text"]} for t in self._all(
                "SELECT who, text FROM turns WHERE requirement_id = ? AND kind IN ('say', 'ask') ORDER BY n",
                req["id"])],
            "defects": [dict(d, from_person=bool(d["from_person"])) for d in self._all(
                "SELECT id, check_id, file, summary, status, failed_fixes, fix_note, verify_note, dispute_reason, "
                "ruling_note, from_person FROM defects WHERE task_id = ? AND status != 'closed' "
                "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", task["id"])],
            "latest_change": latest,
            "task": {"id": task["id"], "title": task["title"], "files": self._task_files(task),
                     "status": task["status"], "round": task["round"], "round_limit": task["round_limit"],
                     "waiting_for_ruling": task["status"] == "noted", "spec": task["spec"]},
        }
        # v0.12 (design 5.12): what was left for the planner on this task, and how the planner ruled. Before the
        # long spec, for the same reason as above.
        notes = self._notes_view(task["id"], ruling=ctx.role == "planner")
        if notes:
            view = {**{k: v for k, v in view.items() if k != "task"}, "notes": notes, "task": view["task"]}
        if ctx.role == "planner" and task["status"] == "noted":
            view["rulings"] = {"waiting": [m["id"] for m in self._blocking(task["id"])],
                               "goes_on_to": task["resume_status"],
                               "refusals_left": max(0, MAX_REFUSALS - self._refusals(task["id"]))}
        if task["kind"] == "dev":  # a part: what it builds on, and what the plan names for the rest (design 5.8)
            view["depends_on_parts"] = [{"title": d["title"], "spec": d["spec"], "files": json.loads(d["files"])}
                                        for d in (self._task(x) for x in json.loads(task["depends_on"] or "[]"))]
            view["other_parts"] = [{"title": t["title"], "files": json.loads(t["files"])}
                                   for t in self._plan_tasks(task["requirement_id"]) if t["id"] != task["id"]]
        elif task["kind"] == "integration":
            view["parts"] = [{"title": t["title"], "spec": t["spec"], "files": json.loads(t["files"])}
                             for t in self._plan_tasks(task["requirement_id"])]
            fb = self._open_feedback(task["requirement_id"])
            if fb:
                view["person_feedback"] = {"text": fb["text"]}
        if task["conflict"] and task["kind"] == "dev":
            # Design 7.3 (v0.12): this part and another, built at once, changed the same lines. What each side
            # was doing, in the plan's words and the implementers' own summaries.
            view["merge_conflict"] = {
                "files": json.loads(task["conflict"]),
                "this_part": self._side(task["id"]),
                "other_side": [self._side(x) for x in json.loads(task["conflict_with"] or "[]")],
                "how": "The requirement branch, which holds the other side's work, was merged into this part's "
                       "worktree, and git could not merge these files: they hold conflict markers. Resolve them so "
                       "that both sides' work is kept and both sides' acceptance checks can still hold. You may "
                       "read every file and run the tests. Change another file only if the resolution needs it."}
        elif task["conflict"]:  # design 7.3: main merged in, these files conflict; what came into main meanwhile
            view["merge_conflict"] = {"files": json.loads(task["conflict"]),
                                      "merged_meanwhile": self._merged_meanwhile(task)}
        return view

    def _side(self, task_id: str) -> dict:
        """One side of a conflict between two parts: what the plan asked of it and what its implementer said of
        each change."""
        t = self._task(task_id)
        return {"title": t["title"], "spec": t["spec"],
                "commits": [r["summary"] for r in self._all(
                    "SELECT summary FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER)", task_id)]}

    def _merged_meanwhile(self, task) -> list[dict]:
        """The other requirements whose work reached main and touches a file this conflict is in: one their plan
        named, or one a change of theirs touched without the plan naming it."""
        conflicted = json.loads(task["conflict"] or "[]")
        out = []
        for r in self._all("SELECT * FROM requirements WHERE id != ? AND status IN ('delivered', ?) "
                           "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", task["requirement_id"], AWAITING):
            files = [f for t in self._active_tasks(r["id"]) for f in json.loads(t["files"])]
            files += [f for c in self._all("SELECT c.unplanned FROM changes c JOIN tasks t ON t.id = c.task_id "
                                           "WHERE t.requirement_id = ?", r["id"]) for f in json.loads(c["unplanned"])]
            if any(owns(files, c) or c in files for c in conflicted):
                out.append({"requirement": r["text"], "plan_summary": r["summary"]})
        return out

    def _start_work(self, ctx) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "todo")
        req = self._requirement(task["requirement_id"])
        if req["status"] != "approved":
            raise RuleError(f"requirement {req['id']} is `{req['status']}`; work starts only after a person approves the plan")
        if task["kind"] == "integration":
            raise RuleError("the integration task is created in review; it is never started")
        waiting = self._waiting_on(task)
        if waiting:
            raise RuleError(f"{task['id']} waits for the parts it depends on: " + ", ".join(t["id"] for t in waiting))
        if self._alignment_under_way(req["id"]):
            raise RuleError(f"{req['id']}'s plan is being checked before work starts (design 5.10); wait for it")
        self.db.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (task["id"],))
        return {"status": "in_progress"}

    def _submit_change(self, ctx, summary: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_progress", "rework")
        still_open = self._defects(task["id"], "open")
        if still_open:
            raise RuleError("defects still open: " + ", ".join(d["id"] for d in still_open)
                            + ". Fix each one and call mark_fixed for it (or, if one is wrong or outside the task, "
                              "leave_note with its `defect_id`: the planner rules on it) before submitting.")
        disputed = self._defects(task["id"], "disputed")
        if disputed:
            raise RuleError("you left a note about these defects: " + ", ".join(d["id"] for d in disputed)
                            + ". The planner rules on them first; end your session now.")
        if not summary.strip():
            raise RuleError("say in one sentence what this change does")
        submission = f"{task['id']}.{task['round']}.{secrets.token_hex(4)}"
        self.db.execute("UPDATE tasks SET pending_summary = ?, pending_submission = ? WHERE id = ?",
                        (summary.strip(), submission, task["id"]))
        return {"submitted": True, "note": "The system will commit your changes and send them on."}

    def _record_change(self, ctx, sha: str, author: str, ignored: list[str] | None = None,
                       changed: list[str] | None = None) -> dict:
        """A commit the scheduler made of a submission. `ignored`: the new files the commit left out (caches,
        logs, big files). `changed`: the paths the commit changed; those the plan did not name for this task
        (and, for a resolved conflict, that were not conflicted) are kept as `unplanned`, for the planner to see."""
        task = self._task(ctx.task_id)
        self._require(task, "in_progress", "rework")
        if not task["pending_submission"]:
            raise RuleError(f"{author} has not called submit_change for {task['id']}")
        if not sha.strip():
            raise RuleError("a change needs a commit")
        named = self._task_files(task) + json.loads(task["conflict"] or "[]")
        unplanned = [p for p in dict.fromkeys(changed or []) if not owns(named, p) and p not in named]
        cid = self._next_id("CH", "changes")
        self.db.execute("INSERT INTO changes (id, task_id, sha, round, summary, author, submission, ignored, "
                        "unplanned) VALUES (?,?,?,?,?,?,?,?,?)",
                        (cid, task["id"], sha, task["round"], task["pending_summary"], author,
                         task["pending_submission"], json.dumps(ignored or [], ensure_ascii=False),
                         json.dumps(unplanned, ensure_ascii=False)))
        # A part with no review of its own is done once committed; it is reviewed with the whole (design 5.8).
        # So is a part whose conflict was just resolved; one with a review of its own is reviewed again.
        status = "developed" if task["kind"] == "dev" and not task["review_first"] else "in_review"
        self.db.execute("UPDATE tasks SET status = ?, pending_summary = NULL, pending_submission = NULL, "
                        "conflict = NULL, conflict_with = NULL, redo = 0 WHERE id = ?", (status, task["id"]))
        # The change carries the notes left while it was made (design 5.12). Do first, then the planner rules:
        # a note that asks for a ruling, or for the person, stops the change here, before anyone builds on it.
        self.db.execute("UPDATE memos SET change_id = ? WHERE task_id = ? AND change_id IS NULL AND status = 'open'",
                        (cid, task["id"]))
        result = {"change_id": cid, "status": status, "unplanned": unplanned}
        if self._blocking(task["id"]):
            self._stop_for_planner(self._task(task["id"]), onward=status)
            result.update(status="noted", goes_on_to=status)
        return result

    def _record_main_merged(self, ctx, sha: str, feedback: bool = False) -> dict:
        """Main merged into the requirement branch with no conflict (design 7.3), before the branch goes into
        main, or before rework on a send-back (`feedback`): recorded as a change, so the next commit starts
        from it. No new review: nothing conflicted."""
        task = self._task(ctx.task_id)
        if task["kind"] != "integration":
            raise RuleError("only the integration task's branch takes main in")
        self._require(task, "accepted", "merged")
        if not sha.strip():
            raise RuleError("a change needs a commit")
        latest = self.latest_change(task["id"])
        cid = None
        if latest is None or latest["sha"] != sha.strip():
            cid = self._next_id("CH", "changes")
            self.db.execute("INSERT INTO changes (id, task_id, sha, round, summary, author, submission, ignored) "
                            "VALUES (?,?,?,?, 'main merged in', 'system', ?, '[]')",
                            (cid, task["id"], sha.strip(), task["round"], f"{task['id']}.main.{secrets.token_hex(4)}"))
        if feedback:
            fb = self._open_feedback(task["requirement_id"])
            if fb is None:
                raise RuleError("no send-back waits to be taken in")
            self.db.execute("UPDATE feedback SET refreshed = 1 WHERE note_id = ?", (fb["note_id"],))
        return {"change_id": cid, "task_id": task["id"]}

    def _record_conflict(self, ctx, files: list[str], feedback: bool = False,
                         conflict_with: list[str] | None = None) -> dict:
        """Merging main into the requirement branch conflicts in `files` (design 7.3): the integration task
        goes to rework, marked, for an implementer to resolve; what it commits is reviewed again.

        Or (v0.12) merging a part into the requirement branch conflicts: that part goes to rework, marked with
        the files and the parts on the other side (`conflict_with`). Once resolved it is `developed` again, or
        back in its own review if it has one. Not a rework round: its round stays as it is."""
        task = self._task(ctx.task_id)
        if task["kind"] == "dev":
            if feedback:
                raise RuleError("a send-back is taken in on the integration task, not on a part")
            if not (task["status"] == "rework" and task["conflict"]):  # else: merged again, after an undo
                self._require(task, "developed", "accepted")
            if not files:
                raise RuleError("name the conflicted files")
            others = [x for x in dict.fromkeys(conflict_with or []) if x != task["id"] and self._one(
                "SELECT 1 FROM tasks WHERE id = ? AND requirement_id = ? AND kind = 'dev'", x, task["requirement_id"])]
            self.db.execute("UPDATE tasks SET status = 'rework', conflict = ?, conflict_with = ?, pending_summary = NULL, "
                            "pending_submission = NULL WHERE id = ?",
                            (json.dumps(files, ensure_ascii=False), json.dumps(others), task["id"]))
            return {"task_id": task["id"], "status": "rework", "conflict": files, "conflict_with": others}
        if task["kind"] != "integration":
            raise RuleError("only a part of a plan, or the integration task, takes a conflict")
        if not (task["status"] == "rework" and task["conflict"]):  # else: main merged in again, after an undo
            self._require(task, "accepted", "merged")
        if not files:
            raise RuleError("name the conflicted files")
        if feedback:
            fb = self._open_feedback(task["requirement_id"])
            if fb is None:
                raise RuleError("no send-back waits to be taken in")
            self.db.execute("UPDATE feedback SET refreshed = 1 WHERE note_id = ?", (fb["note_id"],))
        self.db.execute("UPDATE tasks SET status = 'rework', conflict = ?, pending_summary = NULL, "
                        "pending_submission = NULL WHERE id = ?", (json.dumps(files, ensure_ascii=False), task["id"]))
        return {"task_id": task["id"], "status": "rework", "conflict": files}

    def _mark_fixed(self, ctx, defect_id: str, note: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "rework")
        defect = self._defect(task["id"], defect_id)
        if defect["status"] != "open":
            raise RuleError(f"{defect_id} is `{defect['status']}`, not `open`")
        if not note.strip():
            raise RuleError("say what you changed to fix it")
        self.db.execute("UPDATE defects SET status = 'fixed', fix_note = ? WHERE id = ?", (note.strip(), defect_id))
        return {"defect_id": defect_id, "status": "fixed", "note": "The reviewer will verify it."}

    def _leave_note(self, ctx, kind: str, text: str, defect_id: str = "") -> dict:
        """A note for the planner (design 5.12): the one way an implementer or a reviewer has out of a surprise.
        `info` tells the planner something and stops nothing. `ruling` asks it to decide; `person` says only the
        person can, and the planner decides whether to ask them. With `defect_id`, an implementer says that defect
        is wrong or outside the task, instead of fixing it (as often as it has reason to: no limit per defect)."""
        task = self._task(ctx.task_id)
        if ctx.role == "implementer":
            self._require(task, "in_progress", "rework")
        else:
            self._require(task, "in_review")
        if kind not in NOTE_KINDS:
            raise RuleError("`kind` must be one of " + ", ".join(NOTE_KINDS))
        text = text.strip()
        if not text:
            raise RuleError("write the note: what you met, and what you did or propose")
        if len(text) > MAX_NOTE:
            raise RuleError(f"a note is at most {MAX_NOTE} characters; say what matters for the ruling")
        topic = None
        if defect_id:
            if ctx.role != "implementer":
                raise RuleError("only the implementer leaves a note about a defect it was asked to fix; you report "
                                "and verify defects with your own tools")
            if kind == "info":
                raise RuleError("a note about a defect asks for a ruling: use kind `ruling`")
            self._require(task, "rework")
            defect = self._defect(task["id"], defect_id)
            if defect["status"] != "open":
                raise RuleError(f"{defect_id} is `{defect['status']}`; a note is left about an open defect")
            self.db.execute("UPDATE defects SET status = 'disputed', disputed = disputed + 1, dispute_reason = ? "
                            "WHERE id = ?", (text, defect_id))
            topic = "defect"
        mid = self._note(task, ctx.role, kind, text, topic, defect_id or None, ctx.session)
        if kind == "info":
            hint = "The planner reads it at its next session. Go on with your work."
        elif defect_id:
            hint = ("The planner rules on it. You cannot submit until it has: fix the other open defects, then end "
                    "your session.")
        elif ctx.role == "implementer":
            hint = ("The planner rules on it before anyone builds on your work. Do first: go on by your best judgement "
                    "and call submit_change. Only if you cannot go on without the ruling, end your session now.")
        else:
            hint = ("The planner rules on it once your review is over. Go on: report every defect the checks cover, "
                    "verify the fixes, and call finish_review.")
        return {"note_id": mid, "note": hint}

    def _hold_for_notes(self, ctx) -> dict:
        """A session ended and left a note that waits for a ruling, with nothing submitted and no verdict: the
        task stops for the planner where it is (the scheduler asks for this before it would start another
        session on the task)."""
        task = self._task(ctx.task_id)
        self._require(task, "in_progress", "rework", "in_review")
        if task["pending_submission"]:
            raise RuleError(f"{task['id']} has a submission to commit first")
        if not self._blocking(task["id"]):
            raise RuleError(f"no note on {task['id']} waits for a ruling")
        self._stop_for_planner(task)
        return {"task_id": task["id"], "status": "noted", "goes_on_to": task["status"]}

    def _system_note(self, ctx, text: str, topic: str = "") -> dict:
        """The scheduler's own note to the planner about a task: what it found and could not go on from (a
        resolved merge that still holds conflict markers, say). The task stops for the planner; a submission
        made of that work is void."""
        task = self._task(ctx.task_id)
        if not text.strip():
            raise RuleError("write the note")
        mid = self._note(task, "system", "ruling", text.strip(), topic or None)
        self.db.execute("UPDATE tasks SET pending_summary = NULL, pending_submission = NULL WHERE id = ?", (task["id"],))
        self._stop_for_planner(self._task(task["id"]))
        return {"note_id": mid, "task_id": task["id"], "status": "noted"}

    def _report_defect(self, ctx, check_id: str, file: str, summary: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_review")
        if check_id not in {c["id"] for c in self._checks_of(task)}:
            raise RuleError(f"{check_id} is not an acceptance check of {task['id']}. A defect must cite the "
                            "check it violates; if no check covers the problem, leave the planner a note "
                            "(leave_note, kind `ruling`): it can add a check, and you report the defect in the "
                            "next review.")
        file = file.strip()
        if not file:  # any file: the plan's file list is a hint, and the problem is where it is (v0.12)
            raise RuleError("name the file the problem is in")
        if not summary.strip():
            raise RuleError("say what is wrong and how to reproduce it")
        change = self._one("SELECT id FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER) DESC "
                           "LIMIT 1", task["id"])
        did = self._next_id("D", "defects")
        self.db.execute("INSERT INTO defects (id, task_id, change_id, check_id, file, summary, status) "
                        "VALUES (?,?,?,?,?,?, 'open')", (did, task["id"], change["id"], check_id, file, summary.strip()))
        # Counted, not acted on (design 5.4): which kinds of extreme input the description relies on.
        return {"defect_id": did, "status": "open", LOG_ONLY: {"extreme": limits.classes(summary)}}

    def _verify_fix(self, ctx, defect_id: str, passed: bool, note: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_review")
        defect = self._defect(task["id"], defect_id)
        if defect["status"] != "fixed":
            raise RuleError(f"{defect_id} is `{defect['status']}`; only a defect marked `fixed` can be verified")
        if not isinstance(passed, bool):
            raise RuleError("`passed` must be true or false")
        if passed:
            self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'reviewer', verify_note = ? WHERE id = ?",
                            (note.strip(), defect_id))
            return {"defect_id": defect_id, "status": "closed"}
        failed = defect["failed_fixes"] + 1
        self.db.execute("UPDATE defects SET status = 'open', failed_fixes = ?, verify_note = ? WHERE id = ?",
                        (failed, note.strip(), defect_id))
        if failed >= MAX_FAILED_FIXES:
            # The planner decides, not the person (v0.12, D10): one more try, drop the defect, or ask them.
            mid = self._note(task, "system", "ruling", topic="failed_fix", defect_id=defect_id, text=(
                f"{defect_id} was marked fixed {failed} times and failed verification each time. Rule on this note: "
                "`refuse` keeps the defect and gives the implementer one more try (say in `reason` what to do "
                "differently); `let_through` drops the defect (quote the person's words that show it goes beyond "
                "what they asked for); or ask the person with escalate."))
            self._stop_for_planner(task)
            return {"defect_id": defect_id, "status": "open", "failed_fixes": failed, "noted": mid,
                    "note": "The planner decides on this defect now; end your session."}
        return {"defect_id": defect_id, "status": "open", "failed_fixes": failed}

    def _finish_review(self, ctx, verdict: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_review")
        unverified = self._defects(task["id"], "fixed")
        if unverified:
            raise RuleError("verify these fixes first with verify_fix: " + ", ".join(d["id"] for d in unverified))
        blocking = self._defects(task["id"], "open", "disputed")
        waiting = self._blocking(task["id"])  # the reviewer's own notes: the planner rules before the task goes on
        if verdict == "approve":
            if blocking:
                raise RuleError("cannot approve while defects are open or disputed: " + ", ".join(d["id"] for d in blocking))
            self.db.execute("UPDATE tasks SET status = 'accepted' WHERE id = ?", (task["id"],))
            if waiting:
                self._stop_for_planner(self._task(task["id"]))
                return {"status": "noted", "goes_on_to": "accepted",
                        "note": "The planner rules on your notes first. End your session."}
            return {"status": "accepted"}
        if verdict != "request_changes":
            raise RuleError("verdict must be `approve` or `request_changes`")
        if not blocking:
            raise RuleError("request_changes needs at least one open defect; report it with report_defect")
        rnd = task["round"] + 1
        self.db.execute("UPDATE tasks SET status = 'rework', round = ? WHERE id = ?", (rnd, task["id"]))
        result = {"status": "rework", "open_defects": [d["id"] for d in blocking]}
        if rnd > task["round_limit"]:
            # The planner rules (as before v0.12); when the task uses up what the planner gives it too, the planner
            # must ask the person (_must_ask), and carries their answer out itself.
            self._note(task, "system", "ruling", topic="rounds", text=(
                f"This task has gone through {rnd} rounds of rework, more than its limit of {task['round_limit']}, "
                "and defects are still open. First dismiss every open defect that goes beyond what the person asked "
                "for (dismiss_defect). Then rule on this note: `let_through` gives it "
                f"{EXTRA_ROUNDS} more rounds; or ask the person with escalate."))
            waiting = True
            result["note"] = "The rework round limit is exceeded; the planner rules before the next round."
        if waiting:
            self._stop_for_planner(self._task(task["id"]))
            result.update(status="noted", goes_on_to="rework")
        return result

    def _escalate(self, ctx, question: str, options: list[str], detail: str = "", redo: bool = False) -> dict:
        """Ask the person. Only the planner does, among the agents (v0.12): an implementer or a reviewer leaves
        the planner a note. The options are words for the person to read; the store attaches nothing to them.
        Their answer comes back to the planner, who carries it out with its own actions. Bound to a task, that
        task waits; otherwise the requirement does. The system asks through here too, about its own failures."""
        rid = self._req_of(ctx)
        if self._requirement(rid)["status"] in TERMINAL_REQUIREMENT:
            raise RuleError(f"requirement {rid} is finished")
        if ctx.role == "planner" and self._requirement(rid)["status"] in BEFORE_APPROVAL:
            raise RuleError("before the person approved the plan you talk with them in the conversation: ask with "
                            "reply (kind `ask`), everything in one turn"
                            + ("; the person said to start, so ask nothing more and plan with what you have"
                               if self._requirement(rid)["start_now"] else ""))
        if not question.strip():
            raise RuleError("write the question")
        if (detail or redo) and ctx.role != "system":
            raise RuleError("only the system attaches details to a question")
        given = [o for o in options if o.strip()]
        options = [o for o in given if _norm(o) != ABORT_OPTION]  # the system always adds that one itself
        needed = 1 if ctx.role == "system" else 2  # the system's own questions may offer one way on
        if len(options) < needed:
            dropped = " The option to stop the requirement is always added by the system; do not offer it." \
                if len(given) != len(options) else ""
            raise RuleError(f"give the person at least {['no', 'one', 'two'][needed]} options to choose from.{dropped}")
        task_id = ctx.task_id
        task = self._task(task_id) if task_id else None
        if task:
            if task["status"] == "merged":
                task_id = None  # the work is done; the question is about the requirement (e.g. its report)
            elif task["status"] in TERMINAL_TASK:
                raise RuleError(f"task {task_id} is `{task['status']}`")
        # The system's questions about its own failures keep a submission, so "retry" can really retry the
        # commit. `redo`: the system asks about work that must be done again, so its submission goes too.
        did = self._raise_decision(rid, task_id, ctx.actor, question, options, ["resume"] * len(options), detail,
                                   void_submission=ctx.role != "system" or redo, role=ctx.role)
        if task_id and ctx.role == "planner":  # which notes the person is being asked about
            self.db.execute("UPDATE memos SET decision_id = ? WHERE task_id = ? AND status = 'open' AND kind != 'info'",
                            (did, task_id))
        note = "The person decides now; end your session."
        if ctx.role == "planner":
            note += (" Their answer comes back to you in a new session (`human_answers`): the options do nothing by "
                     "themselves, you carry the answer out.")
        return {"decision_id": did, "note": note}

    def _check_text(self, check_id: str) -> str:
        row = self._one("SELECT text FROM checks WHERE id = ?", check_id)
        return row["text"] if row else check_id

    def _raise_decision(self, rid: str, task_id: str | None, actor: str, question: str, options: list[str],
                        effects: list[str] | None = None, detail: str = "", void_submission: bool = True,
                        role: str = "system") -> str:
        """Stop for a person. A task keeps the status it had, so it can go on from there. One open question
        per task, and one on the requirement itself: two parts of a plan may ask at the same time. A task that
        waits for the planner's ruling (`noted`) stays so: the planner rules once the person has answered."""
        planned = any(t["kind"] for t in self._active_tasks(rid))  # v0.1's single task: one question at a time
        if self._open_on(rid, task_id) or (not planned and self._open_decision(rid)):
            raise RuleError(f"requirement {rid} is already waiting for a person")
        effects = list(effects or ["resume"] * len(options))
        if "abort" not in effects:  # a person can always stop
            options, effects = [*options, ABORT_OPTION], [*effects, "abort"]
        did = self._next_id("Q", "decisions")
        self.db.execute("INSERT INTO decisions (id, requirement_id, task_id, question, options, effects, status, "
                        "raised_by, raised_at, detail, role) VALUES (?,?,?,?,?,?, 'open', ?, ?, ?, ?)",
                        (did, rid, task_id, question, json.dumps(options, ensure_ascii=False), json.dumps(effects),
                         actor, time.time(), detail or None, role))
        if task_id:
            task = self._task(task_id)
            if task["status"] != "noted":
                self.db.execute("UPDATE tasks SET status = 'escalated', resume_status = ? WHERE id = ?",
                                (task["status"], task_id))
            if void_submission:
                # A submission made before the question is void: the implementer must see the answer and
                # submit again, rather than the system committing the old work straight to review.
                self.db.execute("UPDATE tasks SET pending_summary = NULL, pending_submission = NULL WHERE id = ?",
                                (task_id,))
        return did

    def _merge(self, ctx) -> dict:
        task = self._task(ctx.task_id)
        if task["status"] == "developed":
            pass  # a part without a review of its own, merged into the requirement branch
        elif task["status"] != "accepted":
            raise RuleError(f"task {task['id']} is `{task['status']}`; only an accepted task can be merged")
        self.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (task["id"],))
        return {"status": "merged"}

    # --- sessions ------------------------------------------------------------------------------

    def fingerprint(self, rid: str, task_id: str | None = None) -> str:
        """Everything whose change counts as progress: on one task (its row, its defects, the questions on
        it, and the requirement's status), or, with no task, on the whole requirement. Per task so that
        one task moving does not hide another going nowhere (design 7.6)."""
        req = self._requirement(rid)
        if task_id:
            task = self._all("SELECT id, status, round, round_limit, ruling, pending_submission FROM tasks "
                             "WHERE id = ?", task_id)
            defects = self._all("SELECT id, status FROM defects WHERE task_id = ? ORDER BY id", task_id)
            # A question on the requirement itself counts for every task: a session that asked it moved its work.
            decisions = self._one("SELECT COUNT(*) AS n FROM decisions WHERE task_id = ? OR (requirement_id = ? "
                                  "AND task_id IS NULL)", task_id, rid)["n"]
            feedback = self._all("SELECT note_id, status, refreshed FROM feedback WHERE requirement_id = ? ORDER BY ts",
                                 rid) + self._all("SELECT id FROM checks WHERE voided_by IS NOT NULL ORDER BY id")
            # v0.12: a note that waits for a ruling, a ruling, and a change the planner made to the plan all move
            # the work. Not an `info` note: a session that only ever tells the planner things has done nothing.
            notes = self._all("SELECT id, status FROM memos WHERE task_id = ? AND kind != 'info' ORDER BY id", task_id)
            amended = self._one("SELECT COUNT(*) AS n FROM plan_changes WHERE requirement_id = ?", rid)["n"]
            return json.dumps([req["status"], bool(req["report"]), task, defects, decisions, feedback, notes, amended])
        tasks = self._all("SELECT id, status, round, round_limit, ruling, pending_submission FROM tasks "
                          "WHERE requirement_id = ? ORDER BY id", rid)
        defects = self._all("SELECT d.id, d.status FROM defects d JOIN tasks t ON d.task_id = t.id "
                            "WHERE t.requirement_id = ? ORDER BY d.id", rid)
        decisions = self._one("SELECT COUNT(*) AS n FROM decisions WHERE requirement_id = ?", rid)["n"]
        feedback = self._all("SELECT note_id, status, refreshed FROM feedback WHERE requirement_id = ? ORDER BY ts", rid)
        aligned = self._all("SELECT status FROM alignments WHERE requirement_id = ?", rid) + self._all(
            "SELECT id, status FROM align_flags WHERE requirement_id = ? ORDER BY id", rid) + self._all(
            "SELECT r.task_id, r.n FROM spec_revisions r JOIN tasks t ON t.id = r.task_id WHERE t.requirement_id = ? "
            "ORDER BY r.task_id, r.n", rid)
        researched = self._all("SELECT status FROM research WHERE requirement_id = ?", rid) + self._all(
            "SELECT id FROM refs WHERE requirement_id = ? ORDER BY id", rid)
        notes = self._all("SELECT id, status FROM memos WHERE requirement_id = ? AND kind != 'info' ORDER BY id", rid)
        amended = self._one("SELECT COUNT(*) AS n FROM plan_changes WHERE requirement_id = ?", rid)["n"]
        # v0.12, stage 3: a turn said, by either side, and a direction settled.
        talked = [req["settled"], req["start_now"],
                  self._one("SELECT COUNT(*) AS n FROM turns WHERE requirement_id = ?", rid)["n"],
                  self._one("SELECT COUNT(*) AS n FROM readings WHERE requirement_id = ?", rid)["n"]]
        # v0.12, stage 4: a scan begun, handed in, skipped or given up.
        scanned = self._all("SELECT n, status FROM scans WHERE requirement_id = ? ORDER BY n", rid)
        return json.dumps([req["status"], bool(req["report"]), tasks, defects, decisions, feedback, aligned,
                           researched, notes, amended, talked, scanned])

    def _begin_session(self, ctx, agent: str, role: str, purpose: str, harness: str = "") -> dict:
        """Issue a token for a new session and revoke the earlier ones on the same work: on the same task
        for a session bound to one, else on the requirement's sessions bound to no task. Sessions on other
        tasks, which may be running right now, keep theirs (design 7.5). Returns the processes of revoked
        sessions so the scheduler can make sure they are gone."""
        rid = self._req_of(ctx)
        if self._requirement(rid)["status"] in TERMINAL_REQUIREMENT:
            raise RuleError(f"requirement {rid} is finished; no session starts on it")
        if ctx.task_id and self._task(ctx.task_id)["status"] in ("aborted", "void"):
            raise RuleError(f"task {ctx.task_id} is `{self._task(ctx.task_id)['status']}`; no session starts on it")
        scope = ("requirement_id = ? AND task_id = ?", (rid, ctx.task_id)) if ctx.task_id else \
            ("requirement_id = ? AND task_id IS NULL", (rid,))
        stale = self._all(f"SELECT n, pgid, proc_start, started FROM sessions WHERE {scope[0]} AND valid = 1", *scope[1])
        self.db.execute(f"UPDATE sessions SET valid = 0 WHERE {scope[0]} AND valid = 1", scope[1])
        token = secrets.token_hex(16)
        self.db.execute("INSERT INTO sessions (token, agent, role, purpose, requirement_id, task_id, started, "
                        "state_before, harness) VALUES (?,?,?,?,?,?,?,?,?)",
                        (token, agent, role, purpose, rid, ctx.task_id, time.time(),
                         self.fingerprint(rid, ctx.task_id), harness or agent))
        return {"token": token, "revoked": [s for s in stale if s["pgid"]]}

    def _revoke_sessions(self, ctx) -> dict:
        """Revoke every live token, on one requirement or (with none given) everywhere: a scheduler does
        the latter when it starts, since the file lock says every earlier scheduler is dead. Returns the
        processes of every session that never ended, whether or not its token was still valid: a person
        who ends a requirement while no scheduler runs revokes its tokens, but its harness may live on."""
        if ctx.requirement_id:
            where, params = "requirement_id = ?", (ctx.requirement_id,)
        else:
            where, params = "1 = 1", ()
        # Each once: a session that never ended stays unended (an interrupted streak, for stalls()), and
        # weeks later its process group id may belong to something else of the person's.
        stale = self._all(f"SELECT n, pgid, proc_start, started FROM sessions WHERE {where} AND "
                          "(valid = 1 OR ended IS NULL) AND pgid IS NOT NULL AND reaped IS NULL", *params)
        self.db.execute(f"UPDATE sessions SET valid = 0 WHERE {where} AND valid = 1", params)
        self.db.executemany("UPDATE sessions SET reaped = 1 WHERE n = ? AND ended IS NULL", [(s["n"],) for s in stale])
        return {"revoked": stale}

    def _set_session_process(self, ctx, token: str, pgid: int, proc_start: str) -> dict:
        self.db.execute("UPDATE sessions SET pgid = ?, proc_start = ? WHERE token = ?", (pgid, proc_start, token))
        return {}

    def _end_session(self, ctx, token: str, ok: bool, harness_session: str | None = None, seconds: float = 0,
                     tokens_in: int = 0, tokens_cached: int = 0, tokens_out: int = 0, final_text: str = "",
                     error: str = "", limited: str = "", resets_at: float | None = None, limit_text: str = "",
                     resumed: bool = False) -> dict:
        """Close a session, record whether it moved anything, and ask a person after too many that did not.
        A session that hit its account's usage limit pauses that harness instead (design 8.6)."""
        s = self._one("SELECT * FROM sessions WHERE token = ?", token)
        if s is None:
            raise RuleError("unknown session token")
        rid = s["requirement_id"]
        after = self.fingerprint(rid, s["task_id"])
        progressed = after != s["state_before"]
        if s["purpose"] == "review" and s["task_id"] and self._task(s["task_id"])["status"] == "in_review" and \
                not self._one("SELECT 1 FROM memos WHERE task_id = ? AND session = ? AND status = 'open' AND "
                              "kind != 'info'", s["task_id"], s["n"]):
            # A review that never reached a verdict has not moved the task, however many defects it filed:
            # otherwise a reviewer that only ever reports defects would never be stopped. Unless it left the
            # planner a note to rule on: then the planner is next, and the review goes on after the ruling.
            progressed = False
        self.db.execute("UPDATE sessions SET valid = 0, ended = ?, state_after = ?, progressed = ?, ok = ?, "
                        "harness_session = ?, seconds = ?, tokens_in = ?, tokens_cached = ?, tokens_out = ?, "
                        "final_text = ?, error = ?, resumed = ? WHERE token = ?",
                        (time.time(), after, int(progressed), int(ok), harness_session, seconds, tokens_in,
                         tokens_cached, tokens_out, final_text[-4000:], error[-2000:], int(resumed), token))
        result = {"progressed": progressed}
        if limited:
            if limited not in ("timed", "balance"):
                raise RuleError("limited must be `timed` or `balance`")
            result["paused"] = self._pause(dict(s), limited, resets_at, limit_text or error)
            self.db.execute("UPDATE sessions SET limited = ?, limited_until = ? WHERE token = ?",
                            (limited, result["paused"]["until"], token))
        else:
            # The account works again: doubling starts over. A pause still running stays (it was set after
            # this session's last call, perhaps), and so does one waiting for a person.
            self.db.execute("DELETE FROM quota_pauses WHERE harness = ? AND until IS NOT NULL AND until <= ?",
                            (s["harness"] or s["agent"], time.time()))
        stalls = self.stalls(rid, s["task_id"])
        result["stalls"] = stalls
        if not limited and stalls >= MAX_STALLS and s["purpose"] not in ("align", "settle", "research", "scan") and \
                not self._open_on(rid, s["task_id"]) and \
                not self._open_on(rid, None) and \
                self._requirement(rid)["status"] not in TERMINAL_REQUIREMENT:
            # Counted per task, raised about that task: only it, and what waits on it, stops (design 6.3).
            task = self._task(s["task_id"]) if s["task_id"] else None
            task = task if task and task["status"] not in TERMINAL_TASK else None
            if task and s["role"] in ("implementer", "reviewer") and task["status"] in ("in_progress", "rework",
                                                                                         "in_review"):
                # An implementer or a reviewer going nowhere on its task: the planner decides, not the person
                # (v0.12, D11). The note carries no agent's words, only what the system counted.
                result["noted"] = self._note(task, "system", "ruling", topic="stalled", text=(
                    f"{stalls} sessions in a row ({s['role']}, {s['purpose']}) ended without moving this task. Rule on "
                    "this note: `let_through` has it tried once more as it is; `refuse` has it tried once more, and "
                    "your `reason` tells the next session what to do differently; or ask the person with escalate."))
                self._stop_for_planner(task)
            else:
                # The planner's own sessions, and those bound to no task, going nowhere: nobody is left among the
                # agents to decide, so the system asks the person itself. The question carries no agent's words.
                result["escalated"] = self._raise_decision(
                    rid, task["id"] if task else None, "system",
                    f"连续 {stalls} 次尝试都没有任何进展，可能卡住了。要再试一次吗？",
                    ["再试一次", ABORT_OPTION], ["resume", "abort"],
                    detail=f"最后一次：{s['agent']} / {s['purpose']}，会话 #{s['n']}")
        return result

    def stalls(self, rid: str, task_id: str | None | type = ...) -> int:
        """Sessions in a row, most recent first, that ended without moving their work, counted only since
        the last time a person answered a question on the requirement. With `task_id`, only the sessions
        on that task (None: those bound to no task), whose fingerprints are of that task alone; without
        it, every session on the requirement. A session cut short by its account's usage limit, with
        nothing moved, is passed over: it neither counts nor ends the run."""
        since = self._one("SELECT MAX(answered_at) AS t FROM decisions WHERE requirement_id = ?", rid)["t"] or 0
        count, newer_before = 0, None
        scope, params = "", ()
        if task_id is not ...:
            scope, params = (" AND task_id = ?", (task_id,)) if task_id else (" AND task_id IS NULL", ())
        for s in self._all("SELECT ended, progressed, state_before, state_after, limited FROM sessions WHERE "
                           f"requirement_id = ? AND started > ?{scope} ORDER BY n DESC", rid, since, *params):
            if s["ended"] is None or s["progressed"]:
                break  # an interrupted session or one that moved things ends the streak
            if newer_before is not None and s["state_after"] != newer_before:
                break  # something moved between this session and the next one (e.g. a recovered commit)
            newer_before = s["state_before"]
            if not s["limited"]:
                count += 1
        return count

    # --- the account's usage limit (design 8.6) ------------------------------------------------

    def _pause(self, s: dict, kind: str, resets_at: float | None, text: str) -> dict:
        """Pause the harness a session ran on. Sessions that hit the limit together (all started before
        the pause) are one hit; only a session started after it, hitting again, doubles the wait."""
        harness, now = s["harness"] or s["agent"], time.time()
        row = self._one("SELECT * FROM quota_pauses WHERE harness = ?", harness)
        if row and row["until"] is None:
            return {"harness": harness, "until": None, "decision_id": row["decision_id"]}  # a person already handles it
        if row and row["since"] >= s["started"] and kind == "timed":  # the same wave
            until = max(row["until"], resets_at or 0)
            self.db.execute("UPDATE quota_pauses SET until = ? WHERE harness = ?", (until, harness))
            return {"harness": harness, "until": until, "decision_id": None}
        streak = (row["streak"] if row else 0) + 1
        capped = row["capped"] if row else 0
        if kind == "timed" and not resets_at and capped >= MAX_CAPPED:
            kind = "balance"  # waited the longest pause twice with no word on when: it will not come back by itself
        if kind == "timed":
            if resets_at:
                until = max(resets_at, now + 60)
            else:
                wait = min(PAUSE_FIRST_S * 2 ** (streak - 1), PAUSE_MAX_S)
                until, capped = now + wait, capped + (wait >= PAUSE_MAX_S)
            decision = None
        else:
            until = None
            decision = self._raise_account(s["requirement_id"], harness, s["role"], text)
        self.db.execute("INSERT INTO quota_pauses (harness, until, error, streak, capped, decision_id, since, role) "
                        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(harness) DO UPDATE SET until = excluded.until, "
                        "error = excluded.error, streak = excluded.streak, capped = excluded.capped, "
                        "decision_id = excluded.decision_id, since = excluded.since, role = excluded.role",
                        (harness, until, text[:2000], streak, capped, decision, now, s["role"]))
        return {"harness": harness, "until": until, "decision_id": decision}

    def _affected(self, prefer: str | None) -> str | None:
        """The requirement an account question hangs on: `prefer` while it is open, else the oldest open one."""
        if prefer and self._requirement(prefer)["status"] not in (*TERMINAL_REQUIREMENT, AWAITING):
            return prefer
        # Not one waiting for acceptance: nothing runs on it, and stopping it would accept the delivery.
        row = self._one("SELECT id FROM requirements WHERE status NOT IN ('delivered', 'aborted', ?) "
                        "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER) LIMIT 1", AWAITING)
        return row["id"] if row else None

    def _raise_account(self, prefer: str | None, harness: str, role: str, text: str) -> str | None:
        """One question per harness, in plain words; which harness and its own words are detail."""
        rid = self._affected(prefer)
        if rid is None:
            return None  # nobody to ask now; repair_pauses asks once a requirement needs it
        did = self._next_id("Q", "decisions")
        doing = ROLE_WORDS.get(role, "工作")
        self.db.execute("INSERT INTO decisions (id, requirement_id, task_id, question, options, effects, status, "
                        "raised_by, raised_at, detail, kind, harness) VALUES (?,?, NULL, ?,?,?, 'open', 'system', ?,?, "
                        "'account', ?)",
                        (did, rid, f"{doing}用的账号额度用完了，或者余额不足，不会自己恢复，需要你去处理（比如充值或调整套餐）。"
                                   "处理好之后选第一项继续；在这之前，用这个账号的工作都先停着，其他工作照常。",
                         json.dumps([CONTINUE_OPTION, ABORT_OPTION], ensure_ascii=False), json.dumps(["resume", "abort"]),
                         time.time(), f"{harness}: {text}"[:2000], harness))
        return did

    def _clear_pause(self, decision_id: str) -> None:
        self.db.execute("DELETE FROM quota_pauses WHERE decision_id = ?", (decision_id,))

    def _repair_pauses(self, ctx) -> dict:
        """A pause waiting for a person always has its open question: if it has none (its requirement
        finished before a question could be asked, say), ask now on the next requirement it affects."""
        asked = []
        for p in self._all("SELECT * FROM quota_pauses WHERE until IS NULL"):
            d = p["decision_id"] and self._one("SELECT status FROM decisions WHERE id = ?", p["decision_id"])
            if d and d["status"] == "open":
                continue
            did = self._raise_account(None, p["harness"], p["role"], p["error"])
            self.db.execute("UPDATE quota_pauses SET decision_id = ? WHERE harness = ?", (did, p["harness"]))
            if did:
                asked.append(did)
        return {"asked": asked}

    def pause(self, harness: str) -> dict | None:
        """The pause a harness is under now: until a time, or (until None) until a person answers."""
        row = self._one("SELECT * FROM quota_pauses WHERE harness = ? AND (until IS NULL OR until > ?)",
                        harness, time.time())
        return dict(row) if row else None

    def pauses(self) -> list[dict]:
        return self._all("SELECT * FROM quota_pauses WHERE until IS NULL OR until > ? ORDER BY harness", time.time())

    def next_resume(self) -> float | None:
        """The earliest time a timed pause ends, if one is running."""
        return self._one("SELECT MIN(until) AS t FROM quota_pauses WHERE until > ?", time.time())["t"]

    def open_account_decisions(self, rid: str | None = None) -> list[dict]:
        out = []
        for d in self._open_accounts(rid):
            d["options"] = json.loads(d["options"])
            out.append(d)
        return out

    # --- read-only views for the scheduler and the command line --------------------------------

    def config(self, key: str, default: str | None = None) -> str | None:
        row = self._one("SELECT value FROM config WHERE key = ?", key)
        return row["value"] if row else default

    def set_config(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO config (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
                        "excluded.value", (key, value))

    def requirement(self, rid: str) -> dict:
        return dict(self._requirement(rid))

    def requirements(self) -> list[dict]:
        return self._all("SELECT * FROM requirements ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)")

    def task(self, task_id: str) -> dict:
        return dict(self._task(task_id))

    def current_task(self, rid: str) -> dict | None:
        tasks = self._active_tasks(rid)
        return tasks[-1] if tasks else None

    def checks(self, task_id: str, active_only: bool = True) -> list[dict]:
        extra = " AND status = 'active'" if active_only else ""
        return self._all(f"SELECT * FROM checks WHERE task_id = ?{extra} ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)",
                         task_id)

    def defects(self, task_id: str | None = None) -> list[dict]:
        if task_id:
            return self._all("SELECT * FROM defects WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", task_id)
        return self._all("SELECT * FROM defects ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)")

    def blocking_notes(self, task_id: str) -> list[dict]:
        """The notes on a task that wait for the planner's ruling."""
        return self._blocking(task_id)

    def memos(self, rid: str | None = None, task_id: str | None = None) -> list[dict]:
        """Notes to the planner, on one task, on a requirement, or all of them."""
        return self._all("SELECT * FROM memos WHERE (? IS NULL OR requirement_id = ?) AND (? IS NULL OR task_id = ?) "
                         "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", rid, rid, task_id, task_id)

    def plan_changes(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM plan_changes WHERE requirement_id = ? ORDER BY n", rid)

    def latest_change(self, task_id: str) -> dict | None:
        row = self._one("SELECT * FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER) DESC LIMIT 1",
                        task_id)
        return dict(row) if row else None

    def open_decision(self, rid: str) -> dict | None:
        row = self._open_decision(rid)
        if not row:
            return None
        d = dict(row)
        d["options"] = json.loads(d["options"])
        return d

    def decisions(self, rid: str | None = None) -> list[dict]:
        if rid:
            return self._all("SELECT * FROM decisions WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)",
                             rid)
        return self._all("SELECT * FROM decisions ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)")

    def research(self, rid: str) -> dict | None:
        row = self._one("SELECT * FROM research WHERE requirement_id = ?", rid)
        return dict(row) if row else None

    def references(self, rid: str) -> list[dict]:
        return self._refs(rid)

    def alignment(self, rid: str) -> dict | None:
        row = self._one("SELECT * FROM alignments WHERE requirement_id = ?", rid)
        return dict(row) if row else None

    def align_flags(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM align_flags WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", rid)

    def spec_revisions(self, task_id: str) -> list[dict]:
        return self._all("SELECT * FROM spec_revisions WHERE task_id = ? ORDER BY n", task_id)

    def open_feedback(self, rid: str) -> dict | None:
        row = self._open_feedback(rid)
        return dict(row) if row else None

    def feedback(self, rid: str) -> list[dict]:
        return self._all("SELECT f.*, n.text FROM feedback f JOIN notes n ON n.id = f.note_id WHERE "
                         "f.requirement_id = ? ORDER BY f.ts", rid)

    def reports(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM reports WHERE requirement_id = ? ORDER BY n", rid)

    def integration(self, rid: str) -> dict | None:
        row = self._integration(rid)
        return dict(row) if row else None

    def turns(self, rid: str) -> list[dict]:
        """The turns of the conversation before the plan, verbatim, oldest first (design 5.13)."""
        return self._all("SELECT * FROM turns WHERE requirement_id = ? ORDER BY n", rid)

    def conversation(self, rid: str) -> list[dict]:
        """Everything the person and FreeHands said to each other: the turns, and the later questions and answers."""
        return self._conversation(rid)

    def reading(self, rid: str) -> str | None:
        """The planner's latest reading of the requirement, said when it found the direction settled."""
        return self._reading(rid)

    def readings(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM readings WHERE requirement_id = ? ORDER BY n", rid)

    def scan(self, rid: str) -> dict | None:
        """The scan that goes with the planner's latest reading (design 5.14), or None while it has none."""
        row = self._scan(rid)
        return dict(row) if row is not None else None

    def scans(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM scans WHERE requirement_id = ? ORDER BY n", rid)

    def scanning(self, rid: str) -> dict | None:
        """The scan under way on a requirement, if there is one, with `said_since`: how many turns the person has
        said since it began. Those wait for the planner, whose turn comes once the scan is over."""
        row = self._one("SELECT * FROM scans WHERE requirement_id = ? AND status = 'scanning' ORDER BY n DESC LIMIT 1", rid)
        return dict(row, said_since=self._said_since(row)) if row is not None else None

    def notes(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM notes WHERE requirement_id = ? ORDER BY ts", rid)

    def sessions(self, rid: str | None = None) -> list[dict]:
        if rid:
            return self._all("SELECT * FROM sessions WHERE requirement_id = ? ORDER BY n", rid)
        return self._all("SELECT * FROM sessions ORDER BY n")

    def events(self) -> list[dict]:
        return self._all("SELECT * FROM events ORDER BY n")
