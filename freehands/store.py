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
                 +-- rework <--+      any state -> escalated: a decision waits for a person.
    todo -> void (the plan was sent back)       escalated -> aborted, or back to where it was.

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

MAX_FAILED_FIXES = 2  # times one defect may fail verification before a person is asked
ROUND_LIMIT = 4  # rework rounds a task gets before the planner must rule on it
EXTRA_ROUNDS = 2  # rounds a ruling (or a person) grants on top of the current one
MAX_STALLS = 2  # sessions in a row that leave the state unchanged before a person is asked
MIN_QUOTE = 4  # characters a planner's quote must have, so a quote cannot be trivially short
PAUSE_FIRST_S = 15 * 60  # a usage limit that does not say when it comes back: pause this long, doubling
PAUSE_MAX_S = 2 * 3600  # up to this
MAX_CAPPED = 2  # pauses at PAUSE_MAX_S with no word on when it comes back, before a person is asked
CONTINUE_OPTION = "我已经处理好了，继续"
ROLE_WORDS = {"planner": "拆计划和写报告", "implementer": "写代码", "reviewer": "检查代码",
              "researcher": "找可以借鉴的现成项目"}

ABORT_OPTION = "终止这个需求"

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
    defects TEXT, new_requirement TEXT, reason TEXT, ts REAL NOT NULL);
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
CREATE TABLE IF NOT EXISTS events (
    n INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL,
    action TEXT NOT NULL, ok INTEGER NOT NULL, session INTEGER, detail TEXT NOT NULL);
"""

# Which roles may take which action. `system` is the scheduler, `human` is the command line.
ALLOWED = {
    "submit_requirement": {"human"},
    "approve_plan": {"human"},
    "replan": {"human"},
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
    "dispute_defect": {"implementer"},
    "report_defect": {"reviewer"},
    "verify_fix": {"reviewer"},
    "finish_review": {"reviewer"},
    "rule_dispute": {"planner"},
    "dismiss_defect": {"planner"},
    "extend_rounds": {"planner"},
    "write_report": {"planner"},
    "escalate": {"planner", "implementer", "reviewer", "system"},
    "merge": {"system"},
    "begin_session": {"system"},
    "revoke_sessions": {"system"},
    "set_session_process": {"system"},
    "end_session": {"system"},
    "repair_pauses": {"system"},
    # Direction 3 (design 5.9, 7.3).
    "accept_delivery": {"human", "system"},
    "send_back": {"human"},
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
READ_ONLY = {"get_requirement", "get_task"}
# A handler may return facts for the event log alone under this key: the caller never sees them.
LOG_ONLY = "_log_only"
# Actions whose arguments are bound by the session, never chosen by the model.
BOUND = ("requirement_id", "task_id")

TERMINAL_TASK = {"merged", "aborted", "void"}
TERMINAL_REQUIREMENT = {"delivered", "aborted"}
AWAITING = "awaiting_acceptance"  # delivered, waiting for the person to accept or send it back (design 5.9)
OPEN_FEEDBACK = ("open", "asked")  # a send-back not yet taken in: waiting for the planner, or for the person
ALIGNING = ("aligning", "settling")  # an alignment under way: no part may start (design 5.10)
MAX_FLAGS = 30
MAX_REPLACED = 600  # characters revise_spec may replace at once, and at most a third of the spec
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
                ("tasks", "conflict_with", "TEXT"), ("changes", "unplanned", "TEXT NOT NULL DEFAULT '[]'"))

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

    def _human_words(self, requirement_id: str) -> list[str]:
        """Everything a person wrote about this requirement, verbatim: what a planner may quote."""
        words = [self._requirement(requirement_id)["text"]]
        words += [r["text"] for r in self._all("SELECT text FROM notes WHERE requirement_id = ?", requirement_id)]
        words += [r["note"] for r in self._all("SELECT note FROM decisions WHERE requirement_id = ? AND "
                                               "status = 'answered' AND note != ''", requirement_id)]
        words += [r["text"] for r in self._all(
            "SELECT c.text FROM checks c JOIN tasks t ON c.task_id = t.id WHERE t.requirement_id = ? "
            "AND c.source = 'human' AND c.status = 'active'", requirement_id)]
        return [_norm(w) for w in words if w]

    def _check_quote(self, requirement_id: str, quote: str) -> str:
        quote = _norm(quote)
        if len(quote) < MIN_QUOTE:
            raise RuleError(f"quote at least {MIN_QUOTE} characters, copied exactly from the requirement or "
                            "from what a person wrote")
        if not any(quote in words for words in self._human_words(requirement_id)):
            raise RuleError("the quote is not copied exactly from the requirement or from anything a person "
                            "wrote (notes, answers, checks of source `human`). Copy the words, do not paraphrase.")
        return quote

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

    def _approve_plan(self, ctx, add: list[str] | None = None, drop: list[str] | None = None,
                      edit: dict[str, str] | None = None, add_to: dict[str, list[str]] | None = None) -> dict:
        """Accept the plan, optionally changing its checks first. Checks a person adds or rewrites
        are stored as typed and carry source `human`."""
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != "awaiting_approval":
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a plan awaiting approval can be approved")
        tasks = self._active_tasks(rid)
        task_ids = {t["id"] for t in tasks}

        def own_check(check_id):
            row = self._one("SELECT * FROM checks WHERE id = ? AND status = 'active'", check_id)
            if row is None or row["task_id"] not in task_ids:
                raise RuleError(f"{check_id} is not an active check of this plan")
            return row

        for check_id in drop or []:
            own_check(check_id)
            self.db.execute("UPDATE checks SET status = 'dropped' WHERE id = ?", (check_id,))
        for check_id, text in (edit or {}).items():
            own_check(check_id)
            if not text.strip():
                raise RuleError("an edited check needs text; drop it instead")
            self.db.execute("UPDATE checks SET text = ?, source = 'human' WHERE id = ?", (text, check_id))
        added = []
        # A person who approves from the summary does not see the parts (2026-11-29). A line they add to a plan
        # of parts goes to the last part nothing else waits for: it is built after the others, and the review
        # of the whole answers to every part's checks, so the line is checked across all the files.
        needed = {d for t in tasks for d in json.loads(t["depends_on"] or "[]")}
        last = next((t["id"] for t in reversed(tasks) if t["id"] not in needed), tasks[-1]["id"] if tasks else None)
        for text in add or []:
            if not text.strip():
                raise RuleError("an added check needs text")
            target = ctx.task_id or last
            if target not in task_ids:
                raise RuleError(f"{target} is not a part of this plan")
            cid = self._next_id("C", "checks")
            self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'human')", (cid, target, text))
            added.append(cid)
        for target, texts in (add_to or {}).items():  # a plan of parts: new checks, each for the part it names
            if target not in task_ids:
                raise RuleError(f"{target} is not a part of this plan")
            for text in texts:
                if not text.strip():
                    raise RuleError("an added check needs text")
                cid = self._next_id("C", "checks")
                self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'human')",
                                (cid, target, text))
                added.append(cid)
        for t in tasks:
            n = self._one("SELECT COUNT(*) AS n FROM checks WHERE task_id = ? AND status = 'active'", t["id"])["n"]
            if n < 2:
                raise RuleError(f"task {t['id']} would be left with {n} acceptance check(s); it needs at least two")
        self.db.execute("UPDATE requirements SET status = 'approved' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "approved", "added": added}

    def _replan(self, ctx, note: str) -> dict:
        """Send the plan back. The person's reason is kept verbatim; the old tasks are voided, not deleted."""
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != "awaiting_approval":
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a plan awaiting approval can be sent back")
        if not note.strip():
            raise RuleError("say why the plan should be redone; the planner reads exactly what you write")
        nid = self._next_id("N", "notes")
        self.db.execute("INSERT INTO notes (id, requirement_id, kind, text, ts) VALUES (?,?, 'replan', ?, ?)",
                        (nid, rid, note, time.time()))
        voided = [t["id"] for t in self._active_tasks(rid)]
        self.db.execute("UPDATE tasks SET status = 'void' WHERE requirement_id = ? AND status != 'void'", (rid,))
        self.db.execute("UPDATE requirements SET status = 'draft' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "draft", "note_id": nid, "voided": voided}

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
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != AWAITING:
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a delivery waiting for you can be sent back")
        if self._integration(rid) is None:
            raise RuleError(f"{rid} was built without a plan and cannot be sent back; write what is wrong as a new "
                            "requirement")
        if not text.strip():
            raise RuleError("say what is wrong; the planner reads exactly what you write")
        nid = self._next_id("N", "notes")
        now = time.time()
        self.db.execute("INSERT INTO notes (id, requirement_id, kind, text, ts) VALUES (?,?, 'rework', ?, ?)",
                        (nid, rid, text, now))  # exactly as typed
        self.db.execute("INSERT INTO feedback (note_id, requirement_id, status, ts) VALUES (?,?, 'open', ?)",
                        (nid, rid, now))
        self.db.execute("UPDATE requirements SET status = 'approved' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "approved", "note_id": nid}

    def _answer_decision(self, ctx, decision_id: str, choice: int, note: str = "", new_check: str = "") -> dict:
        """Record a person's answer exactly as given, apply its effect, and put the work back in play."""
        d = self._one("SELECT * FROM decisions WHERE id = ?", decision_id)
        if d is None:
            raise RuleError(f"no decision {decision_id}")
        if d["status"] != "open":
            raise RuleError(f"{decision_id} was already answered")
        options, effects = json.loads(d["options"]), json.loads(d["effects"])
        if not isinstance(choice, int) or not 0 <= choice < len(options):
            raise RuleError(f"choice must be 0..{len(options) - 1}")
        effect, _, target = effects[choice].partition(":")
        rid = d["requirement_id"]
        result = {"decision_id": decision_id, "choice": options[choice]}
        added = None
        if new_check.strip():
            if not d["task_id"]:
                raise RuleError("this question is about the requirement, not a task, so a check cannot be added here")
            added = self._next_id("C", "checks")
            self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'human')",
                            (added, d["task_id"], new_check))
        self.db.execute("UPDATE decisions SET status = 'answered', choice = ?, note = ?, new_check = ?, "
                        "answered_at = ? WHERE id = ?", (options[choice], note, added, time.time(), decision_id))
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
            status = task["resume_status"] or task["status"]
            if effect == "retry":  # a fresh allowance of fix attempts for that defect
                self.db.execute("UPDATE defects SET failed_fixes = 0 WHERE id = ?", (target,))
                self.db.execute("UPDATE tasks SET round = round + 1 WHERE id = ?", (task["id"],))
                status = "rework"
            elif effect == "waive":
                self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'human', "
                                "verify_note = 'waived by a person' WHERE id = ?", (target,))
            elif effect == "extend":
                self.db.execute("UPDATE tasks SET round_limit = round + ? WHERE id = ?", (EXTRA_ROUNDS, task["id"]))
                status = "rework"
            elif effect == "accept":
                self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'human', verify_note = "
                                "'accepted as is by a person' WHERE task_id = ? AND status IN ('open', 'disputed')",
                                (task["id"],))
                status = "accepted"
            elif effect != "resume":
                raise RuleError(f"unknown effect {effects[choice]}")
            self.db.execute("UPDATE tasks SET status = ?, resume_status = NULL WHERE id = ?", (status, task["id"]))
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

    def _get_requirement(self, ctx) -> dict:
        rid = ctx.requirement_id or self._req_of(ctx)
        req = dict(self._requirement(rid))
        if ctx.role == "researcher":  # the person's words and answers, the planner's focus, and nothing else
            row = self._one("SELECT * FROM research WHERE requirement_id = ?", rid)
            return {"requirement": {"id": rid, "text": req["text"]},
                    "human_answers": self._answers(rid, None, every=True),
                    "focus": row["focus"] if row else None, "references": self._refs(rid)}
        plans = []
        for t in self._all("SELECT * FROM tasks WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", rid):
            plans.append({
                "task_id": t["id"], "status": t["status"], "title": t["title"], "spec": t["spec"],
                "files": json.loads(t["files"]), "kind": t["kind"],
                "depends_on": json.loads(t["depends_on"] or "[]"), "review_first": bool(t["review_first"]),
                "checks": self._all("SELECT id, text, source, status FROM checks WHERE task_id = ? ORDER BY "
                                    "CAST(SUBSTR(id, 3) AS INTEGER)", t["id"]),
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
        purpose = self._one("SELECT purpose FROM sessions WHERE n = ?", ctx.session)["purpose"] if ctx.session else None
        research = self._research_view(rid) if ctx.session is None or purpose == "plan" else None
        if research:
            view["research"] = research
        reports = self._all("SELECT n, text FROM reports WHERE requirement_id = ? ORDER BY n", rid)
        if len(reports) > 1:
            view["earlier_reports"] = [r["text"] for r in reports[:-1]]
        fb = self._open_feedback(rid)
        if fb:  # design 5.9: the person's words on the last delivery, not taken in yet
            view["person_feedback"] = {"note_id": fb["note_id"], "text": fb["text"],
                                       "decided_to_rework_here": bool(fb["here"])}
        row = self._one("SELECT follows FROM follows WHERE requirement_id = ?", rid)
        if row:  # a new requirement split off another's send-back carries that one's context
            old = self._requirement(row["follows"])
            view["follows"] = {"id": old["id"], "text": old["text"], "plan_summary": old["summary"],
                               "report": old["report"]}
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
            self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'planner')",
                            (self._next_id("C", "checks"), tid, text.strip()))
        self.db.execute("UPDATE requirements SET status = 'awaiting_approval' WHERE id = ?", (rid,))
        return {"task_id": tid, "checks": len(checks), "requirement_status": "awaiting_approval",
                "note": "A person reviews the plan before any work starts."}

    def _create_plan(self, ctx, summary: str, tasks: list[dict]) -> dict:
        """The whole plan in one call (design 5.8, 5.6): every part, its dependencies, and the explanation
        for the person. All or nothing: a refusal creates nothing and names everything to change. A part's
        `files` are optional and bind nothing (v0.12): two parts may name the same place, and what they both
        change there is merged, or resolved by a session of its own (design 7.3)."""
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "draft":
            raise RuleError(f"requirement {rid} is `{req['status']}`; a plan is made only while it is `draft`")
        if self._open_on(rid, None):
            raise RuleError("a question to a person on this requirement is still open; wait for the answer")
        if self._active_tasks(rid):
            raise RuleError("this requirement already has its plan")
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
            checks = t.get("checks")
            if not isinstance(checks, list) or len([c for c in checks if isinstance(c, str) and c.strip()]) < 2:
                problems.append(f"part {label} needs at least two acceptance checks the reviewer can test one by one")
            deps = t.get("depends_on", [])
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                problems.append(f"part {label}: `depends_on` must be a list of part names")
                deps = []
            if not isinstance(t.get("review_first", False), bool):
                problems.append(f"part {label}: `review_first` must be true or false")
            parts[name or label] = {"t": t, "files": files, "deps": [d.strip() for d in deps]}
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
            for text in [c for c in p["t"]["checks"] if isinstance(c, str) and c.strip()]:
                self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'planner')",
                                (self._next_id("C", "checks"), ids[name], text.strip()))
        for name in names:
            self.db.execute("UPDATE tasks SET depends_on = ? WHERE id = ?",
                            (json.dumps([ids[d] for d in parts[name]["deps"]]), ids[name]))
        self.db.execute("UPDATE requirements SET status = 'awaiting_approval', summary = ? WHERE id = ?",
                        (summary.strip(), rid))
        return {"parts": {n: ids[n] for n in names}, "requirement_status": "awaiting_approval",
                "note": "A person reviews the plan before any work starts."}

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

    def _rule_dispute(self, ctx, defect_id: str, verdict: str, reason: str, quote: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "rework")
        defect = self._defect(task["id"], defect_id)
        if defect["status"] != "disputed":
            raise RuleError(f"{defect_id} is `{defect['status']}`; only a disputed defect can be ruled on")
        if not reason.strip():
            raise RuleError("give the reason for the ruling")
        quote = self._check_quote(task["requirement_id"], quote)
        if verdict == "uphold":
            self.db.execute("UPDATE defects SET status = 'open', ruling_note = ?, ruling_quote = ? WHERE id = ?",
                            (reason.strip(), quote, defect_id))
            return {"defect_id": defect_id, "status": "open", "note": "The implementer must fix it."}
        if verdict == "dismiss":
            self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'planner', ruling_note = ?, "
                            "ruling_quote = ? WHERE id = ?", (reason.strip(), quote, defect_id))
            return {"defect_id": defect_id, "status": "closed"}
        raise RuleError("verdict must be `uphold` or `dismiss`")

    def _dismiss_defect(self, ctx, defect_id: str, reason: str, quote: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "rework")
        if not task["ruling"]:
            raise RuleError("open defects can be dismissed only while the task waits for a ruling on its rounds")
        defect = self._defect(task["id"], defect_id)
        if defect["from_person"]:
            raise RuleError(f"{defect_id} comes from the person's own words; only the person can let it go. "
                            "Call escalate if it should not be fixed.")
        if defect["status"] == "disputed":
            raise RuleError(f"{defect_id} is disputed; rule on it with rule_dispute")
        if defect["status"] != "open":
            raise RuleError(f"{defect_id} is `{defect['status']}`; only an open defect can be dismissed")
        if not reason.strip():
            raise RuleError("give the reason for dismissing it")
        quote = self._check_quote(task["requirement_id"], quote)
        self.db.execute("UPDATE defects SET status = 'closed', closed_by = 'planner', ruling_note = ?, "
                        "ruling_quote = ? WHERE id = ?", (reason.strip(), quote, defect_id))
        return {"defect_id": defect_id, "status": "closed"}

    def _extend_rounds(self, ctx, reason: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "rework")
        if not task["ruling"]:
            raise RuleError("the task is not waiting for a ruling on its rounds")
        if not reason.strip():
            raise RuleError("give the reason for more rounds")
        limit = task["round"] + EXTRA_ROUNDS
        self.db.execute("UPDATE tasks SET ruling = 0, ruled = 1, round_limit = ? WHERE id = ?", (limit, task["id"]))
        return {"round_limit": limit, "note": "If the task exceeds this limit too, a person decides."}

    def _write_report(self, ctx, text: str) -> dict:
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
        carry `from_person`: they cannot be disputed, nor dismissed by a ruling."""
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
                if person_check is None:
                    person_check = self._next_id("C", "checks")
                    self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'human')",
                                    (person_check, task["id"], fb["text"]))  # verbatim, never the planner's words
                check_id = person_check
            elif check_id not in known and check_id != person_check:
                raise RuleError(f"defect {i + 1}: {check_id} is not an acceptance check of {task['id']}; cite one, or "
                                "`person` for the person's own words. You cannot write checks: they are frozen.")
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
        """While taking in a send-back: drop a frozen check the person's words now contradict (C12), quoting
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

    def _revise_spec(self, ctx, part: str, old: str, new: str, flags: list[str] | None = None) -> dict:
        """The planner changes the sentences at fault in one part's spec: an exact replacement, small, recorded."""
        self._alignment(ctx, "settling")
        rid = self._req_of(ctx)
        task = self._part(rid, part)
        spec = task["spec"]
        if not old:
            raise RuleError("`old` is the exact text to replace")
        count = spec.count(old)
        if count != 1:
            raise RuleError(f"`old` must appear exactly once in {part}'s spec; it appears {count} times. Copy it exactly, "
                            "with enough around it to be unique.")
        if len(old) > MAX_REPLACED or len(old) > len(spec) / 3 or len(new) > MAX_REPLACED:
            raise RuleError(f"replace only the sentences at fault: at most {MAX_REPLACED} characters, and a third of the "
                            "spec, at once, and no more than that in their place")
        earlier = self._all("SELECT old, new FROM spec_revisions WHERE task_id = ?", part)
        original = len(spec) - sum(len(r["new"]) - len(r["old"]) for r in earlier)  # the spec as the person approved it
        if sum(len(r["old"]) for r in earlier) + len(old) > max(MAX_REPLACED, original / 2):
            raise RuleError(f"{part}'s spec has been changed enough before work starts; keep the rest as it is")
        revised = spec.replace(old, new)
        if not revised.strip():
            raise RuleError("the spec cannot be left empty")
        ids = list(dict.fromkeys(flags or []))
        if not ids:
            raise RuleError("say which points (`flags`, ids like F-1) this revision answers; change only what a point is "
                            "about")
        for fid in ids:
            if not self._one("SELECT 1 FROM align_flags WHERE id = ? AND requirement_id = ? AND task_id = ?", fid, rid,
                             part):
                raise RuleError(f"{fid} is not a point raised on {part}")
        n = self._one("SELECT COUNT(*) AS n FROM spec_revisions WHERE task_id = ?", part)["n"] + 1
        self.db.execute("INSERT INTO spec_revisions (task_id, n, old, new, flags, ts) VALUES (?,?,?,?,?,?)",
                        (part, n, old, new, json.dumps(ids), time.time()))
        self.db.execute("UPDATE tasks SET spec = ? WHERE id = ?", (revised, part))
        return {"part": part, "revision": n}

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
            raise RuleError("the person asked to look for existing projects before the plan. Ask your questions first "
                            "if you have any; once you have none left, call request_research with one sentence of "
                            "focus, and end your session. You plan once the research is in.")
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
            "defects": [dict(d, from_person=bool(d["from_person"])) for d in self._all(
                "SELECT id, check_id, file, summary, status, failed_fixes, fix_note, verify_note, dispute_reason, "
                "ruling_note, from_person FROM defects WHERE task_id = ? AND status != 'closed' "
                "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", task["id"])],
            "latest_change": latest,
            "task": {"id": task["id"], "title": task["title"], "files": self._task_files(task),
                     "status": task["status"], "round": task["round"], "round_limit": task["round_limit"],
                     "waiting_for_ruling": bool(task["ruling"]), "spec": task["spec"]},
        }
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
        if task["ruling"]:
            raise RuleError("the planner must rule on this task's rounds first; stop and let it")
        still_open = self._defects(task["id"], "open")
        if still_open:
            can_dispute = any(not d["disputed"] for d in still_open)
            raise RuleError("defects still open: " + ", ".join(d["id"] for d in still_open)
                            + ". Fix each one and call mark_fixed for it"
                            + (" (or dispute_defect, once per defect)" if can_dispute else "") + " before submitting.")
        disputed = self._defects(task["id"], "disputed")
        if disputed:
            raise RuleError("defects under dispute: " + ", ".join(d["id"] for d in disputed)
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
                        "conflict = NULL, conflict_with = NULL WHERE id = ?", (status, task["id"]))
        return {"change_id": cid, "status": status, "unplanned": unplanned}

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

    def _dispute_defect(self, ctx, defect_id: str, reason: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "rework")
        defect = self._defect(task["id"], defect_id)
        if defect["from_person"]:
            raise RuleError(f"{defect_id} comes from the person's own words and cannot be disputed. If it cannot be "
                            "done, call escalate and let the person decide.")
        if defect["disputed"]:
            raise RuleError(f"{defect_id} was disputed once already; each defect may be disputed only once")
        if defect["status"] != "open":
            raise RuleError(f"{defect_id} is `{defect['status']}`; only an open defect can be disputed")
        if not reason.strip():
            raise RuleError("say why the defect is wrong or out of scope")
        self.db.execute("UPDATE defects SET status = 'disputed', disputed = 1, dispute_reason = ? WHERE id = ?",
                        (reason.strip(), defect_id))
        return {"defect_id": defect_id, "status": "disputed",
                "note": "The planner rules on it. You cannot submit until it has; fix the other defects meanwhile."}

    def _report_defect(self, ctx, check_id: str, file: str, summary: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_review")
        if check_id not in {c["id"] for c in self._checks_of(task)}:
            raise RuleError(f"{check_id} is not an acceptance check of {task['id']}. A defect must cite the "
                            "check it violates; if no check covers the problem, call escalate instead.")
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
            # Asked in plain words, about the requirement the person approved; the technical part is detail,
            # which only the person sees (agents read answered questions, and must not read each other).
            did = self._raise_decision(
                task["requirement_id"], task["id"], "system",
                f"有一处要求修了 {failed} 次，还是没通过检查：「{self._check_text(defect['check_id']).rstrip('。.')}」。要怎么办？",
                ["再让它修一次", "这一处不管了，放行", ABORT_OPTION],
                [f"retry:{defect_id}", f"waive:{defect_id}", "abort"],
                detail=f"{defect_id}，{defect['file']}：{defect['summary']}\n最后一次检查的说明：{note.strip()}")
            return {"defect_id": defect_id, "status": "open", "escalated": did,
                    "note": "A person decides now; end your session."}
        return {"defect_id": defect_id, "status": "open", "failed_fixes": failed}

    def _finish_review(self, ctx, verdict: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_review")
        unverified = self._defects(task["id"], "fixed")
        if unverified:
            raise RuleError("verify these fixes first with verify_fix: " + ", ".join(d["id"] for d in unverified))
        blocking = self._defects(task["id"], "open", "disputed")
        if verdict == "approve":
            if blocking:
                raise RuleError("cannot approve while defects are open or disputed: " + ", ".join(d["id"] for d in blocking))
            self.db.execute("UPDATE tasks SET status = 'accepted' WHERE id = ?", (task["id"],))
            return {"status": "accepted"}
        if verdict != "request_changes":
            raise RuleError("verdict must be `approve` or `request_changes`")
        if not blocking:
            raise RuleError("request_changes needs at least one open defect; report it with report_defect")
        rnd = task["round"] + 1
        self.db.execute("UPDATE tasks SET status = 'rework', round = ? WHERE id = ?", (rnd, task["id"]))
        result = {"status": "rework", "open_defects": [d["id"] for d in blocking]}
        if rnd > task["round_limit"]:
            if task["ruled"]:  # the planner had its say once; now a person decides
                unmet = list(dict.fromkeys(self._check_text(d["check_id"]) for d in blocking))
                result["escalated"] = self._raise_decision(
                    task["requirement_id"], task["id"], "system",
                    f"已经来回修改了 {rnd} 轮，还是没通过检查，超过了上限（之前已经延长过一次）。还没满足的要求："
                    + "；".join(f"「{t.rstrip('。.')}」" for t in unmet) + "。要怎么办？",
                    ["再给两轮", "按现状交付，剩下的问题先不管", ABORT_OPTION], ["extend", "accept", "abort"],
                    detail="\n".join(f"{d['id']}，{d['file']}：{d['summary']}" for d in blocking))
                result.update(status="escalated", note="A person decides now; end your session.")
            else:
                self.db.execute("UPDATE tasks SET ruling = 1 WHERE id = ?", (task["id"],))
                result["note"] = "The rework round limit is exceeded; the planner rules before the next round."
        return result

    def _escalate(self, ctx, question: str, options: list[str], detail: str = "", redo: bool = False) -> dict:
        """Ask a person. Bound to a task, the task stops; otherwise the requirement waits."""
        rid = self._req_of(ctx)
        if self._requirement(rid)["status"] in TERMINAL_REQUIREMENT:
            raise RuleError(f"requirement {rid} is finished")
        if not question.strip():
            raise RuleError("write the question")
        if (detail or redo) and ctx.role != "system":
            raise RuleError("only the system attaches details to a question")
        given = [o for o in options if o.strip()]
        options = [o for o in given if _norm(o) != ABORT_OPTION]  # the system always adds that one itself
        task_id = ctx.task_id
        task = self._task(task_id) if task_id else None
        ruling = bool(task and ctx.role == "planner" and task["ruling"] and task["status"] not in TERMINAL_TASK)
        extra = ["再给两轮", "按现状交付，剩下的问题先不管"] if ruling else []
        unused = []
        if ruling:
            # The choices of a round ruling are fixed and carry real effects. A planner's own options could
            # only resume, and a near-copy such as "再给两轮。" would look like a choice it is not.
            unused, options = options, []
        # The system's questions, and a planner handing a round ruling over, may offer fewer ways on.
        needed = 0 if ruling else 1 if ctx.role == "system" else 2
        if len(options) < needed:
            dropped = " The option to stop the requirement is always added by the system; do not offer it." \
                if len(given) != len(options) else ""
            raise RuleError(f"give the person at least {['no', 'one', 'two'][needed]} options to choose from.{dropped}")
        effects = ["resume"] * len(options)
        if task:
            if task["status"] == "merged":
                task_id = None  # the work is done; the question is about the requirement (e.g. its report)
            elif task["status"] in TERMINAL_TASK:
                raise RuleError(f"task {task_id} is `{task['status']}`")
            elif ruling:
                # Handing the ruling on rounds to a person ends it; the person gets the ruling's own choices.
                self.db.execute("UPDATE tasks SET ruling = 0, ruled = 1 WHERE id = ?", (task_id,))
                options += extra
                effects += ["extend", "accept"]
        # An agent's question voids its own submission (it must see the answer first). The system's
        # questions about its own failures keep it, so "retry" can really retry the commit.
        # `redo`: the system asks about work that must be done again (a merge left unresolved), so its
        # submission goes too, and answering starts a new session rather than committing the same work.
        did = self._raise_decision(rid, task_id, ctx.actor, question, options, effects, detail,
                                   void_submission=ctx.role != "system" or redo)
        result = {"decision_id": did, "note": "A person decides now; end your session."}
        if unused:
            result["note"] += (" The choices for a round ruling are fixed (two more rounds, accept as is, stop); "
                               "your options were not used.")
        return result

    def _check_text(self, check_id: str) -> str:
        row = self._one("SELECT text FROM checks WHERE id = ?", check_id)
        return row["text"] if row else check_id

    def _raise_decision(self, rid: str, task_id: str | None, actor: str, question: str, options: list[str],
                        effects: list[str] | None = None, detail: str = "", void_submission: bool = True) -> str:
        """Stop for a person. A task keeps the status it had, so it can go on from there. One open question
        per task, and one on the requirement itself: two parts of a plan may ask at the same time."""
        planned = any(t["kind"] for t in self._active_tasks(rid))  # v0.1's single task: one question at a time
        if self._open_on(rid, task_id) or (not planned and self._open_decision(rid)):
            raise RuleError(f"requirement {rid} is already waiting for a person")
        effects = list(effects or ["resume"] * len(options))
        if "abort" not in effects:  # a person can always stop
            options, effects = [*options, ABORT_OPTION], [*effects, "abort"]
        did = self._next_id("Q", "decisions")
        self.db.execute("INSERT INTO decisions (id, requirement_id, task_id, question, options, effects, status, "
                        "raised_by, raised_at, detail) VALUES (?,?,?,?,?,?, 'open', ?, ?, ?)",
                        (did, rid, task_id, question, json.dumps(options, ensure_ascii=False), json.dumps(effects),
                         actor, time.time(), detail or None))
        if task_id:
            task = self._task(task_id)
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
            return json.dumps([req["status"], bool(req["report"]), task, defects, decisions, feedback])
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
        return json.dumps([req["status"], bool(req["report"]), tasks, defects, decisions, feedback, aligned,
                           researched])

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
                     error: str = "", limited: str = "", resets_at: float | None = None, limit_text: str = "") -> dict:
        """Close a session, record whether it moved anything, and ask a person after too many that did not.
        A session that hit its account's usage limit pauses that harness instead (design 8.6)."""
        s = self._one("SELECT * FROM sessions WHERE token = ?", token)
        if s is None:
            raise RuleError("unknown session token")
        rid = s["requirement_id"]
        after = self.fingerprint(rid, s["task_id"])
        progressed = after != s["state_before"]
        if s["purpose"] == "review" and s["task_id"] and self._task(s["task_id"])["status"] == "in_review":
            # A review that never reached a verdict has not moved the task, however many defects it filed:
            # otherwise a reviewer that only ever reports defects would never be stopped.
            progressed = False
        self.db.execute("UPDATE sessions SET valid = 0, ended = ?, state_after = ?, progressed = ?, ok = ?, "
                        "harness_session = ?, seconds = ?, tokens_in = ?, tokens_cached = ?, tokens_out = ?, "
                        "final_text = ?, error = ? WHERE token = ?",
                        (time.time(), after, int(progressed), int(ok), harness_session, seconds, tokens_in,
                         tokens_cached, tokens_out, final_text[-4000:], error[-2000:], token))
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
        if not limited and stalls >= MAX_STALLS and s["purpose"] not in ("align", "settle", "research") and \
                not self._open_on(rid, s["task_id"]) and \
                not self._open_on(rid, None) and \
                self._requirement(rid)["status"] not in TERMINAL_REQUIREMENT:
            # Counted per task, asked about that task: only it, and what waits on it, stops (design 6.3).
            task = self._task(s["task_id"]) if s["task_id"] else None
            task = task if task and task["status"] not in TERMINAL_TASK else None
            # The question carries no agent's words: agents read answered questions, and one agent's prose
            # must never reach another. The person sees the last output through the command line.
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

    def has_disputes(self, task_id: str) -> bool:
        return bool(self._defects(task_id, "disputed"))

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

    def notes(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM notes WHERE requirement_id = ? ORDER BY ts", rid)

    def sessions(self, rid: str | None = None) -> list[dict]:
        if rid:
            return self._all("SELECT * FROM sessions WHERE requirement_id = ? ORDER BY n", rid)
        return self._all("SELECT * FROM sessions ORDER BY n")

    def events(self) -> list[dict]:
        return self._all("SELECT * FROM events ORDER BY n")
