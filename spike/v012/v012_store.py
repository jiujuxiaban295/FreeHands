"""Prototype store for v0.12 (S1 conversation, S4 notes to the planner). Subclasses freehands.store.Store at run
time; nothing under freehands/ changes. Used by replay_note.py.

New tables
  turns   the conversation before work starts: every person turn verbatim, every planner turn.
  memos   notes an implementer or reviewer leaves for the planner (kind info | ruling | person), and the ruling.

New actions
  say(text)                         person   a turn of the conversation, stored as typed
  start()                           person   "start": the planner stops asking and makes the plan
  reply(text, ready)                planner  a planner turn; ready=false waits for the person
  leave_note(kind, text)            implementer, reviewer
  rule_note(memo_id, verdict, reason)  planner: let_through | refuse | ask
  drop_check(check_id, reason)      planner: refused when the check came from the person's words (rule 7)

Changed
  _human_words   every person turn is quotable (Store._check_quote then covers the conversation)
  _create_plan   a check may be {"text", "quote"}: the quote is checked and the check is marked from_person
  _record_change a change with open ruling notes stops at `noted` until the planner rules (rule 6)
"""

from __future__ import annotations

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from freehands import store as store_mod  # noqa: E402
from freehands.store import RuleError, Store, _norm  # noqa: E402

EXTRA = """
CREATE TABLE IF NOT EXISTS turns (
    n INTEGER PRIMARY KEY AUTOINCREMENT, requirement_id TEXT NOT NULL REFERENCES requirements(id),
    who TEXT NOT NULL, text TEXT NOT NULL, ready INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS memos (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL, task_id TEXT NOT NULL REFERENCES tasks(id),
    author TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, change_id TEXT, status TEXT NOT NULL,
    verdict TEXT, reason TEXT, ts REAL NOT NULL);
"""
NEW_ACTIONS = {"say": {"human"}, "start": {"human"}, "reply": {"planner"},
               "leave_note": {"implementer", "reviewer"}, "rule_note": {"planner"}, "drop_check": {"planner"}}
MEMO_KINDS = ("info", "ruling", "person")
store_mod.ALLOWED.update(NEW_ACTIONS)


class V012Store(Store):
    UPGRADES = Store.UPGRADES + (("requirements", "start_now", "INTEGER NOT NULL DEFAULT 0"),
                                 ("checks", "from_person", "INTEGER NOT NULL DEFAULT 0"),
                                 ("checks", "quote", "TEXT"))

    def __init__(self, path: str):
        super().__init__(path)
        self.db.executescript(EXTRA)

    # --- S1: the conversation -------------------------------------------------------------------

    def _human_words(self, requirement_id: str) -> list[str]:
        words = super()._human_words(requirement_id)
        return words + [_norm(r["text"]) for r in self._all(
            "SELECT text FROM turns WHERE requirement_id = ? AND who = 'person'", requirement_id)]

    def _say(self, ctx, text: str) -> dict:
        rid = ctx.requirement_id
        if self._requirement(rid)["status"] not in ("draft", "talking"):
            raise RuleError("the conversation is over once the plan is made")
        if not text.strip():
            raise RuleError("say something")
        self.db.execute("INSERT INTO turns (requirement_id, who, text, ts) VALUES (?, 'person', ?, ?)",
                        (rid, text, time.time()))  # verbatim
        self.db.execute("UPDATE requirements SET status = 'draft' WHERE id = ?", (rid,))
        return {"status": "draft"}

    def _start(self, ctx) -> dict:
        rid = ctx.requirement_id
        if self._requirement(rid)["status"] not in ("draft", "talking"):
            raise RuleError("work is already planned")
        self.db.execute("UPDATE requirements SET start_now = 1, status = 'draft' WHERE id = ?", (rid,))
        return {"start_now": True}

    def _reply(self, ctx, text: str, ready: bool = False) -> dict:
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "draft":
            raise RuleError("it is the person's turn")
        if req["start_now"] and not ready:
            raise RuleError("the person said start: make the plan now with what you have")
        self.db.execute("INSERT INTO turns (requirement_id, who, text, ready, ts) VALUES (?, 'planner', ?, ?, ?)",
                        (rid, text, int(ready), time.time()))
        if not ready:
            self.db.execute("UPDATE requirements SET status = 'talking' WHERE id = ?", (rid,))
        return {"status": "draft" if ready else "talking"}

    def _create_plan(self, ctx, summary: str, tasks: list[dict]) -> dict:
        rid = self._req_of(ctx)
        last = self._one("SELECT * FROM turns WHERE requirement_id = ? ORDER BY n DESC LIMIT 1", rid)
        if not self._requirement(rid)["start_now"] and not (last and last["who"] == "planner" and last["ready"]):
            raise RuleError("say in a reply (ready true) that every doubt is cleared, or wait for the person to say start")
        quoted = []
        plain = []
        for t in tasks:
            checks = []
            for c in t.get("checks") or []:
                if isinstance(c, dict):
                    quoted.append((t.get("name"), c["text"], self._check_quote(rid, c.get("quote", ""))))
                    checks.append(c["text"])
                else:
                    checks.append(c)
            plain.append({**t, "checks": checks})
        made = super()._create_plan(ctx, summary, plain)
        for name, text, quote in quoted:
            self.db.execute("UPDATE checks SET from_person = 1, quote = ? WHERE task_id = ? AND text = ?",
                            (quote, made["parts"][name], text.strip()))
        made["from_person_checks"] = len(quoted)
        return made

    def _drop_check(self, ctx, check_id: str, reason: str) -> dict:
        row = self._one("SELECT * FROM checks WHERE id = ?", check_id)
        if row is None:
            raise RuleError(f"no check {check_id}")
        if row["from_person"]:
            raise RuleError(f"{check_id} comes from the person's own words; no agent can drop it. Ask the person.")
        self.db.execute("UPDATE checks SET status = 'dropped' WHERE id = ?", (check_id,))
        return {"check_id": check_id, "status": "dropped"}

    # --- S4: notes to the planner ---------------------------------------------------------------

    def _leave_note(self, ctx, kind: str, text: str) -> dict:
        task = self._task(ctx.task_id)
        if kind not in MEMO_KINDS:
            raise RuleError(f"`kind` is one of {', '.join(MEMO_KINDS)}")
        if not text.strip():
            raise RuleError("write the note")
        mid = self._next_id("M", "memos")
        self.db.execute("INSERT INTO memos (id, requirement_id, task_id, author, kind, text, status, ts) "
                        "VALUES (?,?,?,?,?,?, 'open', ?)", (mid, task["requirement_id"], task["id"], ctx.role,
                                                           kind, text.strip(), time.time()))
        return {"memo_id": mid, "note": "The planner reads it before the review; go on with your work."}

    def _record_change(self, ctx, sha: str, author: str, ignored: list[str] | None = None) -> dict:
        made = super()._record_change(ctx, sha, author, ignored)
        self.db.execute("UPDATE memos SET change_id = ? WHERE task_id = ? AND change_id IS NULL",
                        (made["change_id"], ctx.task_id))
        if self._one("SELECT 1 FROM memos WHERE task_id = ? AND status = 'open' AND kind != 'info'", ctx.task_id):
            self.db.execute("UPDATE tasks SET resume_status = status, status = 'noted' WHERE id = ?", (ctx.task_id,))
            made["status"] = "noted"
        return made

    def _rule_note(self, ctx, memo_id: str, verdict: str, reason: str) -> dict:
        memo = self._one("SELECT * FROM memos WHERE id = ? AND status = 'open'", memo_id)
        if memo is None:
            raise RuleError(f"{memo_id} is not an open note")
        if verdict not in ("let_through", "refuse", "ask"):
            raise RuleError("verdict is let_through, refuse or ask")
        if not reason.strip():
            raise RuleError("give the reason")
        self.db.execute("UPDATE memos SET status = 'ruled', verdict = ?, reason = ? WHERE id = ?",
                        (verdict, reason.strip(), memo_id))
        task = self._task(memo["task_id"])
        if verdict == "ask":
            did = self._raise_decision(task["requirement_id"], task["id"], ctx.actor, reason.strip(), ["照这样做", "不要这样做"])
            return {"decision_id": did}
        if task["status"] == "noted" and not self._one(
                "SELECT 1 FROM memos WHERE task_id = ? AND status = 'open' AND kind != 'info'", task["id"]):
            refused = self._one("SELECT 1 FROM memos WHERE task_id = ? AND change_id = ? AND verdict = 'refuse'",
                                task["id"], memo["change_id"])
            status = "rework" if refused else task["resume_status"]
            self.db.execute("UPDATE tasks SET status = ?, resume_status = NULL, round = round + ? WHERE id = ?",
                            (status, 1 if refused else 0, task["id"]))
            return {"memo_id": memo_id, "task_status": status}
        return {"memo_id": memo_id}

    def memos(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM memos WHERE requirement_id = ? ORDER BY ts", rid)

    def turns(self, rid: str) -> list[dict]:
        return self._all("SELECT * FROM turns WHERE requirement_id = ? ORDER BY n", rid)


__all__ = ["V012Store", "json"]
