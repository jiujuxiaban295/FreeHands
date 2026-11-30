"""Prototype tool surface for direction 1 of v0.2 (review converges in one pass): freehands/mcp_server.py
over a Store with a probe ledger and root-cause defects. Started by a harness as its MCP server (the replay
points the Codex adapter at this file, as limits_server.py is attached).

What it adds, all checked by the store, no model:
  * record_probe (reviewer): the situations this review probed and what came of each (`holds`, `defect`
    with the defect id, `not_checkable` with why). Rows go into a `probes` table with the task's round, so
    the ledger survives the session and the next round's reviewer reads it.
  * report_defect needs `root_cause` (the one wrong rule, not the symptom), `scope` (every entry path or
    condition a fix must cover, at least one), `conditions` (what must hold at once for it to show),
    `reach` (everyday, occasional, rare_combination) and `everyday_distance` (one sentence).
  * finish_review is refused until this round has at least one probe, and every defect filed this round has
    at least as many probes linked to it as its scope has entries: the reviewer walked the paths it named.
  * get_task shows `probe_ledger` (every probe of this task, every round) and, per defect, its root cause,
    scope, conditions and reach, so a rework covers the whole scope and a re-review continues the ledger.
"""

from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from freehands import mcp_server, store as store_module, tools  # noqa: E402
from freehands.store import RuleError, Store  # noqa: E402

OUTCOMES = ("holds", "defect", "not_checkable")
REACH = ("everyday", "occasional", "rare_combination")
STR = {"type": "string"}
LIST = {"type": "array", "items": STR}

PROBES = """CREATE TABLE IF NOT EXISTS probes (
    n INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, round INTEGER NOT NULL, session INTEGER,
    situation TEXT NOT NULL, outcome TEXT NOT NULL, defect_id TEXT, note TEXT, ts REAL NOT NULL)"""
DEFECT_COLUMNS = (("root_cause", "TEXT"), ("scope", "TEXT"), ("conditions", "TEXT"), ("reach", "TEXT"),
                  ("everyday_distance", "TEXT"))


def prepare(db) -> None:
    """The schema this surface expects, on a raw sqlite3 connection or a Store's (idempotent)."""
    db.execute(PROBES)
    have = {r[1] for r in db.execute("PRAGMA table_info(defects)")}
    for column, kind in DEFECT_COLUMNS:
        if column not in have:
            db.execute(f"ALTER TABLE defects ADD COLUMN {column} {kind}")


class LedgerStore(Store):
    def __init__(self, path: str):
        super().__init__(path)
        prepare(self.db)

    def _probes_of(self, task_id: str) -> list[dict]:
        return self._all("SELECT round, situation, outcome, defect_id, note FROM probes WHERE task_id = ? ORDER BY n",
                         task_id)

    def _record_probe(self, ctx, probes: list) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_review")
        if not probes:
            raise RuleError("record at least one probe")
        ids = {d["id"] for d in self._all("SELECT id FROM defects WHERE task_id = ?", task["id"])}
        rows = []
        for i, p in enumerate(probes, 1):
            if not isinstance(p, dict):
                raise RuleError(f"probe {i} must be an object with `situation` and `outcome`")
            situation, outcome = str(p.get("situation") or "").strip(), p.get("outcome")
            defect_id, note = p.get("defect_id"), str(p.get("note") or "").strip()
            if not situation:
                raise RuleError(f"probe {i}: say what situation you probed")
            if outcome not in OUTCOMES:
                raise RuleError(f"probe {i}: `outcome` must be one of {', '.join(OUTCOMES)}")
            if outcome == "defect" and defect_id not in ids:
                raise RuleError(f"probe {i}: a probe that found a defect names it in `defect_id` (one of this task's "
                                "defects); report the defect first")
            if outcome == "not_checkable" and not note:
                raise RuleError(f"probe {i}: say in `note` why it could not be checked")
            if defect_id is not None and defect_id not in ids:
                raise RuleError(f"probe {i}: {defect_id} is not a defect of this task")
            rows.append((task["id"], task["round"], ctx.session, situation, outcome, defect_id, note, time.time()))
        self.db.executemany("INSERT INTO probes (task_id, round, session, situation, outcome, defect_id, note, ts) "
                            "VALUES (?,?,?,?,?,?,?,?)", rows)
        n = self._one("SELECT COUNT(*) AS n FROM probes WHERE task_id = ? AND round = ?", task["id"], task["round"])["n"]
        return {"recorded": len(rows), "probes_this_round": n}

    def _report_defect(self, ctx, check_id: str, file: str, summary: str, root_cause: str = "",
                       scope: list[str] | None = None, conditions: list[str] | None = None, reach: str = "",
                       everyday_distance: str = "") -> dict:
        scope = [s.strip() for s in (scope or []) if isinstance(s, str) and s.strip()]
        conditions = [c.strip() for c in (conditions or []) if isinstance(c, str) and c.strip()]
        if not root_cause.strip():
            raise RuleError("name the root cause in `root_cause`: the one wrong rule or assumption, not the symptom")
        if not scope:
            raise RuleError("list in `scope` every entry path or condition a fix must cover (at least one)")
        if reach not in REACH:
            raise RuleError(f"`reach` must be one of {', '.join(REACH)}")
        if not everyday_distance.strip():
            raise RuleError("say in `everyday_distance`, in one sentence, how often an ordinary user meets this")
        result = super()._report_defect(ctx, check_id, file, summary)
        self.db.execute("UPDATE defects SET root_cause = ?, scope = ?, conditions = ?, reach = ?, everyday_distance = ? "
                        "WHERE id = ?", (root_cause.strip(), json.dumps(scope, ensure_ascii=False),
                                         json.dumps(conditions, ensure_ascii=False), reach, everyday_distance.strip(),
                                         result["defect_id"]))
        result["note"] = (f"Record a probe (record_probe, defect_id {result['defect_id']}) for each of the "
                          f"{len(scope)} entries of its scope before you finish.")
        return result

    def _finish_review(self, ctx, verdict: str) -> dict:
        task = self._task(ctx.task_id)
        self._require(task, "in_review")
        rnd = task["round"]
        if not self._one("SELECT 1 FROM probes WHERE task_id = ? AND round = ?", task["id"], rnd):
            raise RuleError("record what you probed with record_probe before you finish: every situation you checked "
                            "and its outcome")
        short = []
        for d in self._all("SELECT d.id, d.scope FROM defects d JOIN changes c ON d.change_id = c.id "
                           "WHERE d.task_id = ? AND c.round = ? AND d.scope IS NOT NULL", task["id"], rnd):
            need = len(json.loads(d["scope"]))
            have = self._one("SELECT COUNT(*) AS n FROM probes WHERE task_id = ? AND round = ? AND defect_id = ?",
                             task["id"], rnd, d["id"])["n"]
            if have < need:
                short.append(f"{d['id']} ({have} of {need})")
        if short:
            raise RuleError("walk the scope of each defect first: record a probe with its defect_id for every entry "
                            "of its scope (outcome `defect` where it misbehaves, `holds` where it does not): "
                            + ", ".join(short))
        return super()._finish_review(ctx, verdict)

    def _get_task(self, ctx) -> dict:
        view = super()._get_task(ctx)
        extra = {r["id"]: r for r in self._all("SELECT id, root_cause, scope, conditions, reach, everyday_distance "
                                                "FROM defects WHERE task_id = ?", ctx.task_id)}
        for d in view["defects"]:
            e = extra.get(d["id"])
            if e and e["root_cause"]:
                d.update(root_cause=e["root_cause"], scope=json.loads(e["scope"]),
                         conditions=json.loads(e["conditions"] or "[]"), reach=e["reach"],
                         everyday_distance=e["everyday_distance"])
        if ctx.role == "reviewer":
            view["probe_ledger"] = self._probes_of(ctx.task_id)
            view["probe_ledger_note"] = (
                "What earlier reviews of this task probed, and what came of it. Continue from it rather than "
                "starting over: verify each fixed defect on every path of its scope, then probe the situations the "
                "ledger does not cover yet, and record every probe of this round with record_probe.")
        return view


tools.TOOLS["record_probe"] = tools.tool(
    "record_probe",
    "Record in the ledger what you probed in this review: each situation you checked, by reading or running "
    "code, and its outcome. The next review of this task reads the ledger and continues from it.",
    {"probes": {"type": "array", "minItems": 1, "items": {
        "type": "object", "additionalProperties": False, "required": ["situation", "outcome"],
        "properties": {
            "situation": {**STR, "description": "What you probed: the entry path or condition and the concrete "
                                                "steps, in one sentence."},
            "outcome": {"type": "string", "enum": list(OUTCOMES),
                        "description": "holds: it behaves as the checks say; defect: it shows a defect you reported "
                                       "(name it in defect_id); not_checkable: you could not check it (say why)."},
            "defect_id": {**STR, "description": "The defect this probe found or belongs to (its scope)."},
            "note": {**STR, "description": "What you ran and what you saw, briefly."}}}}},
    ("probes",))

tools.TOOLS["report_defect"] = tools.tool(
    "report_defect",
    "Record one defect in the change under review: one per root cause, covering every path that cause shows up "
    "on. It must cite the acceptance check it violates and a file the task owns; a problem no check covers is not "
    "a defect: use escalate.",
    {"check_id": STR, "file": STR,
     "summary": {**STR, "description": "What is wrong and how to reproduce it, in one or two sentences."},
     "root_cause": {**STR, "description": "The one wrong rule or assumption in the code behind it, not the symptom."},
     "scope": {**LIST, "minItems": 1,
               "description": "Every entry path or condition a correct fix must cover (callers, events, timers, "
                              "load, user actions, settings), the ones you saw misbehave and the ones that only "
                              "share the cause."},
     "conditions": {**LIST, "description": "Every condition that must hold at once for the defect to show."},
     "reach": {"type": "string", "enum": list(REACH),
               "description": "How often an ordinary user of this requirement meets that combination."},
     "everyday_distance": {**STR, "description": "One sentence: how far this is from everyday use."}},
    ("check_id", "file", "summary", "root_cause", "scope", "conditions", "reach", "everyday_distance"))

tools.BY_PURPOSE[("reviewer", "review")] = ["get_task", "record_probe", "report_defect", "verify_fix",
                                             "finish_review", "escalate"]
store_module.ALLOWED["record_probe"] = {"reviewer"}
mcp_server.Store = LedgerStore

if __name__ == "__main__":
    mcp_server.main()
