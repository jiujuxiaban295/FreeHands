"""E2 store: round one's V012Store (notes to the planner) plus what a conflict between two parts needs. Subclasses at
run time; nothing under freehands/ changes. Imported by e2_conflict.py (the scheduler's side) and by e2_server.py (the
MCP server the scripted agents talk to), so both sides run the same rules.

Changed (each marked "E2" below; the line counts are in the README)
  _create_plan     round one's conversation gate is skipped: E2 starts at an approved plan, not at the conversation
  _record_conflict a part (kind dev) may take a conflict too, from `developed` or `accepted`; the scheduler names
                   the parts on the other side (`conflict_with`)
  _get_task        a part in conflict sees the conflicted files, its own title, spec and commit summaries, and the
                   same for each part on the other side; every task sees the notes on it and the planner's rulings
  _leave_note      a resolver that gives up (a note of kind ruling or person while in conflict, nothing submitted)
                   stops its part at `noted` at once: there is no change to wait for
New
  system_note      the scheduler's own note to the planner (markers left after a resolution claimed done)
Tools
  resolve          get_task, submit_change, leave_note (no escalate: the resolver never asks the person)
  notes            the planner: get_requirement, get_task, rule_note, escalate
"""

from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for p in (ROOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from freehands import store as store_mod, tools  # noqa: E402
from freehands.store import RuleError, Store  # noqa: E402
from v012_store import V012Store  # noqa: E402

store_mod.ALLOWED["system_note"] = {"system"}

tools.TOOLS["leave_note"] = tools.tool(
    "leave_note", "Leave a note for the planner, who is the only one who can ask the person. `info` tells it something "
    "(go on with your work); `ruling` asks it to decide (if you cannot go on, end your session after this).",
    {"kind": {"type": "string", "enum": ["info", "ruling", "person"]}, "text": tools.STR}, ("kind", "text"))
tools.TOOLS["rule_note"] = tools.tool(
    "rule_note", "Rule on a note: let_through, refuse (the part goes back with your reason as its instruction), or ask "
    "(you ask the person).", {"memo_id": tools.STR, "verdict": {"type": "string", "enum": ["let_through", "refuse", "ask"]},
                              "reason": tools.STR}, ("memo_id", "verdict", "reason"))
tools.BY_PURPOSE[("implementer", "resolve")] = ["get_task", "submit_change", "leave_note"]
tools.BY_PURPOSE[("planner", "notes")] = ["get_requirement", "get_task", "rule_note", "escalate"]


class E2Store(V012Store):
    UPGRADES = V012Store.UPGRADES + (("tasks", "conflict_with", "TEXT"),)

    def _create_plan(self, ctx, summary: str, tasks: list[dict]) -> dict:  # E2: no conversation gate
        return Store._create_plan(self, ctx, summary, tasks)

    def _record_conflict(self, ctx, files: list[str], feedback: bool = False,
                         conflict_with: list[str] | None = None) -> dict:
        task = self._task(ctx.task_id)
        if task["kind"] != "dev":
            return super()._record_conflict(ctx, files, feedback)
        # E2: a part whose merge into the requirement branch conflicts goes back to rework, marked
        if not (task["status"] == "rework" and task["conflict"]):
            self._require(task, "developed", "accepted")
        if not files:
            raise RuleError("name the conflicted files")
        self.db.execute("UPDATE tasks SET status = 'rework', conflict = ?, conflict_with = ?, pending_summary = NULL, "
                        "pending_submission = NULL WHERE id = ?",
                        (json.dumps(files), json.dumps(conflict_with or []), task["id"]))
        return {"task_id": task["id"], "status": "rework", "conflict": files}

    def _side(self, tid: str) -> dict:
        t = self._task(tid)
        return {"title": t["title"], "spec": t["spec"],
                "commits": [r["summary"] for r in self._all(
                    "SELECT summary FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER)", tid)]}

    def _get_task(self, ctx) -> dict:
        view = super()._get_task(ctx)
        task = self._task(ctx.task_id)
        if task["kind"] == "dev" and task["conflict"]:  # E2: both sides' intent, not what reached main
            view["merge_conflict"] = {
                "files": json.loads(task["conflict"]),
                "this_part": self._side(task["id"]),
                "other_side": [self._side(x) for x in json.loads(task["conflict_with"] or "[]")],
                "how": "The requirement branch, which holds the other side, was merged into your part's worktree; "
                       "git could not merge these files. Resolve them so both sides' work is kept. You may read any "
                       "file and run the tests. If you must change another file, change it and leave an `info` note "
                       "saying which and why. If both cannot be kept, leave a `ruling` note saying why and end."}
        view["notes"] = [{"id": m["id"], "author": m["author"], "kind": m["kind"], "text": m["text"],
                          "status": m["status"], "verdict": m["verdict"], "reason": m["reason"]}
                         for m in self._all("SELECT * FROM memos WHERE task_id = ? ORDER BY ts", task["id"])]
        return view

    def _leave_note(self, ctx, kind: str, text: str) -> dict:
        made = super()._leave_note(ctx, kind, text)
        task = self._task(ctx.task_id)
        if kind != "info" and task["status"] == "rework" and task["conflict"] and not task["pending_submission"]:
            # E2: the resolver gives up; nothing will be committed, so the part stops here for the planner
            self.db.execute("UPDATE tasks SET resume_status = 'rework', status = 'noted' WHERE id = ?", (task["id"],))
            made["note"] = "The planner rules on it; end your session now."
        return made

    def _system_note(self, ctx, text: str) -> dict:
        task = self._task(ctx.task_id)
        mid = self._next_id("M", "memos")
        self.db.execute("INSERT INTO memos (id, requirement_id, task_id, author, kind, text, status, ts) "
                        "VALUES (?,?,?, 'system', 'ruling', ?, 'open', ?)",
                        (mid, task["requirement_id"], task["id"], text, time.time()))
        self.db.execute("UPDATE tasks SET resume_status = 'rework', status = 'noted', pending_summary = NULL, "
                        "pending_submission = NULL WHERE id = ?", (task["id"],))
        return {"memo_id": mid}
