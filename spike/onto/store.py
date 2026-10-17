"""The ontology store: typed objects, the links between them, and actions with rules.

Objects   task, check (acceptance check), change (a commit), defect, decision (for a human)
Links     check -> task, change -> task, defect -> change + check + file, decision -> task
Actions   every write goes through `act()`, which checks the caller's role and the object's
          state, then records the attempt in `events` whether or not it was allowed.

Agents never message each other. An agent reads its task, writes objects, and the scheduler
decides what runs next from task.status alone.

Task lifecycle:
    todo -> in_progress -> in_review -> accepted -> merged
                 ^             |
                 +-- rework <--+        any state -> escalated: the chain stops and a decision waits
                                        for a human. Their answer is written here as typed, by the
                                        system, and the task goes back to the status it had.
"""

from __future__ import annotations

import json
import sqlite3
import time

MAX_REWORK = 2  # times one defect may fail verification before it goes to a human

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, spec TEXT NOT NULL, files TEXT NOT NULL,
    status TEXT NOT NULL, round INTEGER NOT NULL DEFAULT 0, pending_summary TEXT,
    resume_status TEXT);
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), text TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'planner');
CREATE TABLE IF NOT EXISTS changes (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), sha TEXT NOT NULL,
    round INTEGER NOT NULL, summary TEXT NOT NULL, author TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS defects (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
    change_id TEXT NOT NULL REFERENCES changes(id), check_id TEXT NOT NULL REFERENCES checks(id),
    file TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL,
    failed_fixes INTEGER NOT NULL DEFAULT 0, fix_note TEXT, verify_note TEXT);
CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), question TEXT NOT NULL,
    options TEXT NOT NULL, effects TEXT NOT NULL, status TEXT NOT NULL, raised_by TEXT NOT NULL,
    choice TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS events (
    n INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL,
    action TEXT NOT NULL, ok INTEGER NOT NULL, detail TEXT NOT NULL);
"""

# Which roles may take which action. `system` is the scheduler itself.
ALLOWED = {
    "create_task": {"planner"},
    "get_task": {"planner", "implementer", "reviewer", "system"},
    "start_work": {"system"},
    "submit_change": {"implementer"},
    "record_change": {"system"},
    "mark_fixed": {"implementer"},
    "report_defect": {"reviewer"},
    "verify_fix": {"reviewer"},
    "finish_review": {"reviewer"},
    "escalate": {"planner", "implementer", "reviewer"},
    "merge": {"system"},
    # Only a person answers a decision, and the answer is stored as typed: no model relays it.
    "answer_decision": {"human"},
}


class RuleError(Exception):
    """An action the rules forbid. The message is written for the agent that tried it."""


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # --- the one entry point for every action ------------------------------------------------

    def act(self, actor: str, role: str, action: str, **args) -> dict:
        """Run `action` as `actor`. Refusals raise RuleError; both outcomes are logged."""
        try:
            if role not in ALLOWED.get(action, ()):
                raise RuleError(f"role `{role}` may not {action}")
            self.db.execute("BEGIN IMMEDIATE")
            try:
                result = getattr(self, f"_{action}")(actor, **args)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        except RuleError as refusal:
            self._log(actor, role, action, False, {"args": args, "refused": str(refusal)})
            raise
        self._log(actor, role, action, True, {"args": args, "result": result if action != "get_task" else "…"})
        return result

    def _log(self, actor, role, action, ok, detail) -> None:
        self.db.execute("INSERT INTO events (ts, actor, role, action, ok, detail) VALUES (?,?,?,?,?,?)",
                        (time.time(), actor, role, action, int(ok), json.dumps(detail, ensure_ascii=False)))

    # --- helpers -----------------------------------------------------------------------------

    def _one(self, sql, *params):
        return self.db.execute(sql, params).fetchone()

    def _all(self, sql, *params):
        return [dict(row) for row in self.db.execute(sql, params)]

    def _next_id(self, prefix: str, table: str) -> str:
        return f"{prefix}-{self._one(f'SELECT COUNT(*) AS n FROM {table}')['n'] + 1}"

    def _task(self, task_id: str) -> sqlite3.Row:
        task = self._one("SELECT * FROM tasks WHERE id = ?", task_id)
        if task is None:
            raise RuleError(f"no task {task_id}")
        return task

    def _require(self, task: sqlite3.Row, *statuses: str) -> None:
        if task["status"] not in statuses:
            raise RuleError(f"task {task['id']} is `{task['status']}`; this needs it to be "
                            f"{' or '.join(f'`{s}`' for s in statuses)}")

    def _defects(self, task_id: str, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return self._all(f"SELECT * FROM defects WHERE task_id = ? AND status IN ({marks}) ORDER BY id",
                         task_id, *statuses)

    # --- actions -----------------------------------------------------------------------------

    def _create_task(self, actor, title: str, spec: str, files: list[str], checks: list[str]) -> dict:
        if not title.strip() or not spec.strip():
            raise RuleError("a task needs a title and a spec")
        if not files:
            raise RuleError("a task must name the files it owns, so ownership is never ambiguous")
        if len(checks) < 2:
            raise RuleError("a task needs at least two acceptance checks the reviewer can test one by one")
        task_id = self._next_id("T", "tasks")
        self.db.execute("INSERT INTO tasks (id, title, spec, files, status) VALUES (?,?,?,?, 'todo')",
                        (task_id, title.strip(), spec.strip(), json.dumps(files)))
        for text in checks:
            self.db.execute("INSERT INTO checks (id, task_id, text) VALUES (?,?,?)",
                            (self._next_id("C", "checks"), task_id, text.strip()))
        return {"task_id": task_id, "checks": len(checks)}

    def _get_task(self, actor, task_id: str) -> dict:
        task = dict(self._task(task_id))
        task["files"] = json.loads(task["files"])
        task.pop("pending_summary")
        task.pop("resume_status")
        return {
            "task": task,
            "acceptance_checks": self._all("SELECT id, text, source FROM checks WHERE task_id = ? "
                                           "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", task_id),
            "human_answers": self._all("SELECT id AS decision_id, question, choice, note FROM decisions "
                                       "WHERE task_id = ? AND status = 'answered' ORDER BY id", task_id),
            "defects": self._all("SELECT id, check_id, file, summary, status, failed_fixes, fix_note, verify_note "
                                 "FROM defects WHERE task_id = ? AND status != 'closed' ORDER BY id", task_id),
            "latest_change": self._one("SELECT id, sha, round, summary FROM changes WHERE task_id = ? "
                                       "ORDER BY round DESC LIMIT 1", task_id) and dict(
                self._one("SELECT id, sha, round, summary FROM changes WHERE task_id = ? "
                          "ORDER BY round DESC LIMIT 1", task_id)),
        }

    def _start_work(self, actor, task_id: str) -> dict:
        self._require(self._task(task_id), "todo")
        self.db.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (task_id,))
        return {"status": "in_progress"}

    def _submit_change(self, actor, task_id: str, summary: str) -> dict:
        task = self._task(task_id)
        self._require(task, "in_progress", "rework")
        still_open = self._defects(task_id, "open")
        if still_open:
            raise RuleError("defects still open: " + ", ".join(d["id"] for d in still_open)
                            + ". Fix each one and call mark_fixed for it before submitting.")
        if not summary.strip():
            raise RuleError("say in one sentence what this change does")
        self.db.execute("UPDATE tasks SET pending_summary = ? WHERE id = ?", (summary.strip(), task_id))
        return {"submitted": True, "note": "The system will commit your files and send them to review."}

    def _record_change(self, actor, task_id: str, sha: str, author: str) -> dict:
        task = self._task(task_id)
        self._require(task, "in_progress", "rework")
        if not task["pending_summary"]:
            raise RuleError(f"{author} has not called submit_change for {task_id}")
        change_id = self._next_id("CH", "changes")
        self.db.execute("INSERT INTO changes (id, task_id, sha, round, summary, author) VALUES (?,?,?,?,?,?)",
                        (change_id, task_id, sha, task["round"], task["pending_summary"], author))
        self.db.execute("UPDATE tasks SET status = 'in_review', pending_summary = NULL WHERE id = ?", (task_id,))
        return {"change_id": change_id, "status": "in_review"}

    def _report_defect(self, actor, task_id: str, check_id: str, file: str, summary: str) -> dict:
        task = self._task(task_id)
        self._require(task, "in_review")
        if self._one("SELECT 1 FROM checks WHERE id = ? AND task_id = ?", check_id, task_id) is None:
            raise RuleError(f"{check_id} is not an acceptance check of {task_id}. A defect must cite the "
                            "check it violates; if no check covers the problem, call escalate instead.")
        if file not in json.loads(task["files"]):
            raise RuleError(f"{file} is not one of this task's files: {json.loads(task['files'])}")
        change = self._one("SELECT id FROM changes WHERE task_id = ? ORDER BY round DESC LIMIT 1", task_id)
        defect_id = self._next_id("D", "defects")
        self.db.execute("INSERT INTO defects (id, task_id, change_id, check_id, file, summary, status) "
                        "VALUES (?,?,?,?,?,?, 'open')", (defect_id, task_id, change["id"], check_id, file, summary.strip()))
        return {"defect_id": defect_id, "status": "open"}

    def _mark_fixed(self, actor, task_id: str, defect_id: str, note: str) -> dict:
        self._require(self._task(task_id), "rework")
        defect = self._one("SELECT * FROM defects WHERE id = ? AND task_id = ?", defect_id, task_id)
        if defect is None:
            raise RuleError(f"no defect {defect_id} on {task_id}")
        if defect["status"] != "open":
            raise RuleError(f"{defect_id} is `{defect['status']}`, not `open`")
        self.db.execute("UPDATE defects SET status = 'fixed', fix_note = ? WHERE id = ?", (note.strip(), defect_id))
        return {"defect_id": defect_id, "status": "fixed", "note": "The reviewer will verify it."}

    def _verify_fix(self, actor, task_id: str, defect_id: str, passed: bool, note: str) -> dict:
        self._require(self._task(task_id), "in_review")
        defect = self._one("SELECT * FROM defects WHERE id = ? AND task_id = ?", defect_id, task_id)
        if defect is None:
            raise RuleError(f"no defect {defect_id} on {task_id}")
        if defect["status"] != "fixed":
            raise RuleError(f"{defect_id} is `{defect['status']}`; only a defect marked `fixed` can be verified")
        if passed:
            self.db.execute("UPDATE defects SET status = 'closed', verify_note = ? WHERE id = ?", (note.strip(), defect_id))
            return {"defect_id": defect_id, "status": "closed"}
        failed = defect["failed_fixes"] + 1
        self.db.execute("UPDATE defects SET status = 'open', failed_fixes = ?, verify_note = ? WHERE id = ?",
                        (failed, note.strip(), defect_id))
        if failed >= MAX_REWORK:
            decision = self._raise_decision(
                task_id, actor,
                f"{defect_id} ({defect['summary']}) failed verification {failed} times. Last note: {note.strip()}",
                ["give the implementer one more round", "accept the defect and ship", "stop the task"],
                [f"retry:{defect_id}", f"waive:{defect_id}", "abort"])
            return {"defect_id": defect_id, "status": "open", "escalated": decision}
        return {"defect_id": defect_id, "status": "open", "failed_fixes": failed}

    def _finish_review(self, actor, task_id: str, verdict: str) -> dict:
        task = self._task(task_id)
        self._require(task, "in_review")
        unverified = self._defects(task_id, "fixed")
        if unverified:
            raise RuleError("verify these fixes first with verify_fix: " + ", ".join(d["id"] for d in unverified))
        open_defects = self._defects(task_id, "open")
        if verdict == "approve":
            if open_defects:
                raise RuleError("cannot approve while defects are open: " + ", ".join(d["id"] for d in open_defects))
            self.db.execute("UPDATE tasks SET status = 'accepted' WHERE id = ?", (task_id,))
            return {"status": "accepted"}
        if verdict == "request_changes":
            if not open_defects:
                raise RuleError("request_changes needs at least one open defect; report it with report_defect")
            self.db.execute("UPDATE tasks SET status = 'rework', round = round + 1 WHERE id = ?", (task_id,))
            return {"status": "rework", "open_defects": [d["id"] for d in open_defects]}
        raise RuleError("verdict must be `approve` or `request_changes`")

    def _escalate(self, actor, task_id: str, question: str, options: list[str]) -> dict:
        self._task(task_id)
        if len(options) < 2:
            raise RuleError("give the human at least two options to choose from")
        return {"decision_id": self._raise_decision(task_id, actor, question, options)}

    def _raise_decision(self, task_id: str, actor: str, question: str, options: list[str],
                        effects: list[str] | None = None) -> str:
        """Stop the task for a human. The status it had is kept, so it can go on from there."""
        task = self._task(task_id)
        if task["status"] == "escalated":
            raise RuleError(f"task {task_id} is already waiting for a human")
        decision_id = self._next_id("Q", "decisions")
        self.db.execute("INSERT INTO decisions (id, task_id, question, options, effects, status, raised_by) "
                        "VALUES (?,?,?,?,?, 'open', ?)",
                        (decision_id, task_id, question, json.dumps(options, ensure_ascii=False),
                         json.dumps(effects or ["resume"] * len(options)), actor))
        self.db.execute("UPDATE tasks SET status = 'escalated', resume_status = ? WHERE id = ?",
                        (task["status"], task_id))
        return decision_id

    def _answer_decision(self, actor, decision_id: str, choice: int, note: str = "", new_check: str = "") -> dict:
        """Record a person's answer exactly as given, apply its effect, and put the task back in play.

        `note` and `new_check` are stored verbatim. A new check becomes an acceptance check like
        any other, so the reviewer can hold the change to it and cite it in a defect.
        """
        decision = self._one("SELECT * FROM decisions WHERE id = ?", decision_id)
        if decision is None:
            raise RuleError(f"no decision {decision_id}")
        if decision["status"] != "open":
            raise RuleError(f"{decision_id} was already answered")
        options, effects = json.loads(decision["options"]), json.loads(decision["effects"])
        if not 0 <= choice < len(options):
            raise RuleError(f"choice must be 0..{len(options) - 1}")
        task = self._task(decision["task_id"])
        effect, _, target = effects[choice].partition(":")
        status = task["resume_status"]
        if effect == "retry":  # a fresh allowance of fix attempts for that defect
            self.db.execute("UPDATE defects SET failed_fixes = 0 WHERE id = ?", (target,))
            self.db.execute("UPDATE tasks SET round = round + 1 WHERE id = ?", (task["id"],))
            status = "rework"
        elif effect == "waive":
            self.db.execute("UPDATE defects SET status = 'closed', verify_note = 'waived by a human' WHERE id = ?",
                            (target,))
        elif effect == "abort":
            status = "aborted"
        added = None
        if new_check.strip():
            added = self._next_id("C", "checks")
            self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'human')",
                            (added, task["id"], new_check.strip()))
        self.db.execute("UPDATE decisions SET status = 'answered', choice = ?, note = ? WHERE id = ?",
                        (options[choice], note, decision_id))
        self.db.execute("UPDATE tasks SET status = ?, resume_status = NULL WHERE id = ?", (status, task["id"]))
        return {"decision_id": decision_id, "choice": options[choice], "task_status": status, "new_check": added}

    def _merge(self, actor, task_id: str) -> dict:
        task = self._task(task_id)
        if task["status"] != "accepted":
            raise RuleError(f"task {task_id} is `{task['status']}`; only an accepted task can be merged")
        self.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (task_id,))
        return {"status": "merged"}

    # --- read-only views for the scheduler and reports ---------------------------------------

    def status(self, task_id: str) -> str:
        return self._task(task_id)["status"]

    def pending_summary(self, task_id: str) -> str | None:
        """Set once the implementer has declared its work done but the system has not committed it yet."""
        return self._task(task_id)["pending_summary"]

    def last_task(self) -> str | None:
        row = self._one("SELECT id FROM tasks ORDER BY CAST(SUBSTR(id, 3) AS INTEGER) DESC LIMIT 1")
        return row["id"] if row else None

    def events(self) -> list[dict]:
        return self._all("SELECT * FROM events ORDER BY n")

    def decisions(self) -> list[dict]:
        return self._all("SELECT * FROM decisions ORDER BY id")
