"""Prototype of the "known limits" gate: freehands/mcp_server.py over a Store with the gate's rules.
Started by a harness as its MCP server (the replay points the Codex adapter at this file).

Rules (all checked by the store, no model):
  * report_defect needs a literal `trigger`, `expected`, `observed` and `who_hits`; `named` needs a
    verbatim quote of the person.
  * the trigger and the description are linted (limits.py). A defect that relies on a kind of
    extreme input the person's words do not ask for is stored as `deferred`: a known limit that
    never blocks, is not shown to the implementer, and goes into the delivery report.
  * one root cause, one defect: a trigger equal (ignoring spaces and case) to that of a defect of
    the task that is not closed is refused; one equal to a deferred defect is deferred too.
  * verify_fix(passed=false) is refused when its note brings in a kind of extreme input that the
    defect itself did not rely on: that is a new finding, to be reported (and deferred) instead.
  * a reviewer's question to a person about such inputs is refused.
  * deferred defects do not count for request_changes, so a review that found only known limits
    must approve (this is v0.1's rule unchanged: only `open` defects count).
  * ids are MAX+1, not COUNT+1.
"""

from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from freehands import mcp_server, tools  # noqa: E402
from freehands.store import RuleError, Store  # noqa: E402
import limits  # noqa: E402

WHO = ("named", "everyday", "mistake", "edge")
STR = {"type": "string"}


class GatedStore(Store):
    def __init__(self, path: str):
        super().__init__(path)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(defects)")}
        for column, kind in (("trigger", "TEXT"), ("trigger_key", "TEXT"), ("expected", "TEXT"),
                             ("observed", "TEXT"), ("who_hits", "TEXT"), ("quote", "TEXT"), ("lint", "TEXT")):
            if column not in have:
                self.db.execute(f"ALTER TABLE defects ADD COLUMN {column} {kind}")

    def _next_id(self, prefix: str, table: str) -> str:
        n = self._one(f"SELECT MAX(CAST(SUBSTR(id, {len(prefix) + 2}) AS INTEGER)) AS n FROM {table}")["n"] or 0
        return f"{prefix}-{n + 1}"

    def _blocking_kinds(self, rid: str, *texts: str) -> list[str]:
        words = self._human_words(rid)
        return [k for k in limits.classes(*texts) if not limits.unlocked(k, words)]

    def _report_defect(self, ctx, check_id: str, file: str, summary: str, trigger: str = "", expected: str = "",
                       observed: str = "", who_hits: str = "", quote: str = "") -> dict:
        task = self._task(ctx.task_id)
        rid = task["requirement_id"]
        if not (1 <= len(trigger.strip()) <= 2000) or not expected.strip() or not observed.strip():
            raise RuleError("give `trigger` (the exact input that shows the problem, as a user of this project gives "
                            "it), `expected` and `observed`")
        if who_hits not in WHO:
            raise RuleError(f"`who_hits` must be one of {', '.join(WHO)}")
        if who_hits == "named":
            self._check_quote(rid, quote)
        key = re.sub(r"\s+", "", trigger).casefold()
        same = self._one("SELECT id, status FROM defects WHERE task_id = ? AND trigger_key = ? AND status != 'closed'",
                         task["id"], key)
        if same and same["status"] != "deferred":
            raise RuleError(f"this is the same input as {same['id']}: one root cause, one defect. Mention the other "
                            "places it shows up in that defect instead.")
        result = super()._report_defect(ctx, check_id, file, summary)
        kinds = self._blocking_kinds(rid, trigger, summary, expected, observed)
        status = "deferred" if kinds or same else "open"
        self.db.execute("UPDATE defects SET status = ?, trigger = ?, trigger_key = ?, expected = ?, observed = ?, "
                        "who_hits = ?, quote = ?, lint = ? WHERE id = ?",
                        (status, trigger.strip(), key, expected.strip(), observed.strip(), who_hits, quote.strip(),
                         json.dumps(limits.classes(trigger, summary, expected, observed)), result["defect_id"]))
        if status == "deferred":
            return {"defect_id": result["defect_id"], "status": "deferred", "kinds": kinds,
                    "note": "Recorded as a known limit: it relies on input beyond ordinary use (" + ", ".join(kinds or
                            ["same input as a known limit"]) + "). It does not block, the implementer will not see "
                            "it, and the person is told in the delivery report. Do not look for more inputs of this "
                            "kind; if nothing else blocks, approve."}
        return {"defect_id": result["defect_id"], "status": "open"}

    def _verify_fix(self, ctx, defect_id: str, passed: bool, note: str) -> dict:
        if passed is False:
            task = self._task(ctx.task_id)
            defect = self._defect(task["id"], defect_id)
            own = set(json.loads(defect["lint"] or "[]"))
            new = [k for k in self._blocking_kinds(task["requirement_id"], note) if k not in own]
            if new:
                raise RuleError("judge the fix against the defect as it was filed. A failure that needs a more extreme "
                                f"input ({', '.join(new)}) is a new finding: report it with report_defect, where it is "
                                "recorded as a known limit.")
        return super()._verify_fix(ctx, defect_id, passed, note)

    def _escalate(self, ctx, question: str, options: list[str], detail: str = "") -> dict:
        if ctx.role == "reviewer":
            kinds = self._blocking_kinds(self._req_of(ctx), question, *options)
            if kinds:
                raise RuleError("inputs beyond ordinary use are not a decision for a person: report them with "
                                "report_defect and they are recorded as known limits")
        return super()._escalate(ctx, question, options, detail)

    def _get_task(self, ctx) -> dict:
        view = super()._get_task(ctx)
        limits_ = [d for d in view["defects"] if d["status"] == "deferred"]
        view["defects"] = [d for d in view["defects"] if d["status"] != "deferred"]
        if ctx.role in ("reviewer", "planner") and limits_:
            rows = {r["id"]: r for r in self._all("SELECT id, check_id, trigger, lint FROM defects WHERE task_id = ? "
                                                  "AND status = 'deferred'", ctx.task_id)}
            view["known_limits"] = [{"id": d["id"], "check_id": rows[d["id"]]["check_id"],
                                     "trigger": rows[d["id"]]["trigger"], "kinds": json.loads(rows[d["id"]]["lint"])}
                                    for d in limits_]
        return view


tools.TOOLS["report_defect"] = tools.tool(
    "report_defect",
    "Record one defect in the change under review. It must cite the acceptance check it violates and a file the "
    "task owns; a problem no check covers is not a defect. Inputs beyond ordinary use (numbers with more than 25 "
    "digits, exponents beyond 300, a value repeated thousands of times, control characters in names, runtime limits, "
    "objects built to break code) are recorded as known limits: they do not block and the person is told in the "
    "delivery report. One root cause, one defect: mention the other places it shows up in the same defect.",
    {"check_id": STR, "file": STR,
     "summary": {**STR, "description": "What is wrong, in one or two sentences."},
     "trigger": {**STR, "description": "The exact input that shows the problem, as a user of this project gives it: "
                                       "a call of the public interface with literal values, a command line, or file "
                                       "content."},
     "expected": {**STR, "description": "What should happen."},
     "observed": {**STR, "description": "What happens instead."},
     "who_hits": {"type": "string", "enum": list(WHO),
                  "description": "Who gives this input. named: the person's words name this case (quote them); "
                                 "everyday: normal use; mistake: a plausible user error such as a hand-edited file, a "
                                 "typo or a missing field; edge: an input no user of this project would give."},
     "quote": {**tools.QUOTE, "description": "Required when who_hits is named: the person's words, copied exactly."}},
    ("check_id", "file", "summary", "trigger", "expected", "observed", "who_hits"))

mcp_server.Store = GatedStore

if __name__ == "__main__":
    mcp_server.main()
