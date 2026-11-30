"""Prototype of v0.2 direction 2: the planner and the reviewer align the plan's details before work starts.

After the person approves the plan and before any part starts, the reviewer reads the part of the plan
the person never sees (each part's spec and every acceptance check) and says, for every check, how it
will judge it; it flags where a check is ambiguous and where the spec prescribes something the check,
read as the person meant it, would call a defect. The planner decides each point. Then work starts,
and the implementer and every later review see the aligned criteria next to the checks.

Built on freehands.store.Store by subclassing; nothing under freehands/ is changed. Store side only:
no model is called here (spike/v02/test_align.py tests it; align_server.py serves it to a harness).

Objects (four tables the subclass adds):
    alignments      one row per requirement: whose pass it is, how many passes each side has had, and
                    digests of what the person approved (active checks, plan summary) taken when the
                    alignment began
    align_points    A-n: what the reviewer raised. kind `criterion` (how it will judge one check),
                    `ambiguity` (a check that can be read two ways), `conflict` (the spec prescribes
                    something the check would reject; `spec_quote` is copied verbatim from the spec)
    criteria        J-n: the judging criterion attached to a check. Additive: it never replaces the
                    check's text, and a newer one supersedes the older one on the same check
    spec_revisions  every version of every part's spec, rev 0 being the one the planner first wrote

Who writes what:
    reviewer (purpose `align`)  propose_criterion, flag_point, object_point, finish_pass
    planner  (purpose `align`)  decide_point, set_criterion, revise_spec, finish_pass
    system                      begin_alignment, skip_alignment
The reviewer only proposes; the planner decides. A point's decision is `adopt` (its criterion holds;
a conflict must also be resolved by a spec revision), `keep` (the plan stays as written; the reply
must quote the check or the person's words it rests on, as rulings do, R1), or `ask_person` (the
point would change what the person gets: one plain question to the person, and the work waits).

Round limit: the reviewer has one pass, and a second one only if the planner kept something it
raised; in the second pass it may object once per point, nothing new. The planner's second pass is
final: whatever is still disputed stays as the planner decided. ALIGN_PASSES caps both sides.

Frozen boundary (design 5.5): no alignment action changes a check's text, its status or the plan
summary; every write re-checks the digests and refuses if they moved. Criteria are added beside
checks; only the spec may be revised, by exact substring edits, with the history kept. Files and
dependencies cannot be revised at all.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from freehands import store as store_mod  # noqa: E402
from freehands.store import RuleError, Store, _norm  # noqa: E402

ALIGN_PASSES = 2  # passes each side may have; the planner's last one is final
MAX_CRITERION = 800  # characters: a criterion is a rule for one check, not a second spec
POINT_KINDS = ("ambiguity", "conflict")
DECISIONS = ("adopt", "keep", "ask_person")

SCHEMA = """
CREATE TABLE IF NOT EXISTS alignments (
    requirement_id TEXT PRIMARY KEY REFERENCES requirements(id), status TEXT NOT NULL,
    reviewer_passes INTEGER NOT NULL DEFAULT 0, planner_passes INTEGER NOT NULL DEFAULT 0,
    checks_digest TEXT NOT NULL, summary_digest TEXT NOT NULL, decision_id TEXT, started REAL NOT NULL,
    ended REAL);
CREATE TABLE IF NOT EXISTS align_points (
    id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL, task_id TEXT, check_id TEXT NOT NULL, kind TEXT NOT NULL,
    text TEXT NOT NULL, spec_quote TEXT, proposal TEXT, pass INTEGER NOT NULL, status TEXT NOT NULL,
    reply TEXT, quote TEXT, decided_pass INTEGER, objection TEXT, decision_id TEXT);
CREATE TABLE IF NOT EXISTS criteria (
    id TEXT PRIMARY KEY, check_id TEXT NOT NULL REFERENCES checks(id), text TEXT NOT NULL, point_id TEXT,
    slot TEXT NOT NULL, author TEXT NOT NULL, status TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS spec_revisions (
    task_id TEXT NOT NULL REFERENCES tasks(id), rev INTEGER NOT NULL, spec TEXT NOT NULL, author TEXT NOT NULL,
    reason TEXT NOT NULL, resolves TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY (task_id, rev));
"""

# Runtime additions to the store's role table (freehands/store.py is not edited).
NEW_ACTIONS = {
    "begin_alignment": {"system"}, "skip_alignment": {"system"},
    "get_plan": {"reviewer", "planner", "system"},
    "propose_criterion": {"reviewer"}, "flag_point": {"reviewer"}, "object_point": {"reviewer"},
    "decide_point": {"planner"}, "set_criterion": {"planner"}, "revise_spec": {"planner"},
    "finish_pass": {"reviewer", "planner"},
}
store_mod.ALLOWED.update(NEW_ACTIONS)
store_mod.READ_ONLY.add("get_plan")


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def worth_aligning(tasks: list[dict], checks: list[dict]) -> dict:
    """A size rule to decide whether a plan gets an alignment step at all (open question 'cost'). The
    thresholds are guesses for the spike to measure against, not findings."""
    chars = sum(len(t["spec"]) for t in tasks)
    return {"spec_chars": chars, "checks": len(checks), "parts": len(tasks),
            "worth": chars >= 3000 or len(checks) >= 8 or len(tasks) >= 2}


class AlignStore(Store):
    def __init__(self, path: str):
        super().__init__(path)
        self.db.executescript(SCHEMA)

    # --- helpers --------------------------------------------------------------------------------

    def _alignment(self, rid: str):
        row = self._one("SELECT * FROM alignments WHERE requirement_id = ?", rid)
        if row is None:
            raise RuleError(f"requirement {rid} has no alignment")
        return row

    def _session_pass(self, ctx) -> None:
        if ctx.session is not None:
            purpose = self._one("SELECT purpose FROM sessions WHERE n = ?", ctx.session)["purpose"]
            if purpose != "align":
                raise RuleError("alignment actions belong to an alignment session")

    def _approved_state(self, rid: str) -> tuple[str, str]:
        checks = self._all("SELECT c.id, c.text, c.source, c.status FROM checks c JOIN tasks t ON c.task_id = t.id "
                           "WHERE t.requirement_id = ? AND t.status != 'void' ORDER BY c.id", rid)
        return digest(checks), digest(self._requirement(rid)["summary"] or "")

    def _turn(self, ctx, role: str):
        """The alignment, checked to be this side's turn and still what the person approved."""
        self._session_pass(ctx)
        rid = self._req_of(ctx)
        a = self._alignment(rid)
        if a["status"] != role:
            raise RuleError(f"the alignment is `{a['status']}`; it is not the {role}'s turn")
        if self._approved_state(rid) != (a["checks_digest"], a["summary_digest"]):
            raise RuleError("the checks or the plan summary changed since the person approved them; alignment "
                            "may never change them. Stop and leave it to the system.")
        return rid, a

    def _plan_check(self, rid: str, check_id: str):
        row = self._one("SELECT c.*, t.requirement_id AS rid FROM checks c JOIN tasks t ON c.task_id = t.id "
                        "WHERE c.id = ? AND c.status = 'active' AND t.status != 'void'", check_id)
        if row is None or row["rid"] != rid:
            raise RuleError(f"{check_id} is not an active acceptance check of this plan")
        return row

    def _criteria(self, check_id: str) -> list[dict]:
        """A check's active criteria: its base one first (how it is judged), then one per adopted point."""
        return self._all("SELECT id, text, author, slot, point_id FROM criteria WHERE check_id = ? AND status = "
                         "'active' ORDER BY slot != 'base', CAST(SUBSTR(id, 3) AS INTEGER)", check_id)

    def _base(self, check_id: str):
        return self._one("SELECT * FROM criteria WHERE check_id = ? AND slot = 'base' AND status = 'active'", check_id)

    def _attach(self, check_id: str, text: str, author: str, point_id: str | None, slot: str = "base") -> str:
        """Add a criterion to a check. It supersedes only the one in the same slot: the base slot holds how the
        check is judged (a reviewer's criterion point or the planner's set_criterion); each adopted ambiguity or
        conflict has a slot of its own, so two points on one check never overwrite each other (seen in the
        real probe: C-11 had two conflicts and the second wiped the first)."""
        text = text.strip()
        if not text:
            raise RuleError("a criterion needs text")
        if len(text) > MAX_CRITERION:
            raise RuleError(f"a criterion is at most {MAX_CRITERION} characters: one rule for one check")
        self.db.execute("UPDATE criteria SET status = 'superseded' WHERE check_id = ? AND slot = ? AND status = "
                        "'active'", (check_id, slot))
        jid = self._next_id("J", "criteria")
        self.db.execute("INSERT INTO criteria (id, check_id, text, point_id, slot, author, status, ts) VALUES "
                        "(?,?,?,?,?,?, 'active', ?)", (jid, check_id, text, point_id, slot, author, time.time()))
        return jid

    def _point(self, rid: str, point_id: str):
        row = self._one("SELECT * FROM align_points WHERE id = ? AND requirement_id = ?", point_id, rid)
        if row is None:
            raise RuleError(f"no point {point_id} in this alignment")
        return row

    def _words_or_checks(self, rid: str) -> list[str]:
        """What a planner's `keep` may rest on: the person's own words, or a check the person approved."""
        checks = [r["text"] for r in self._all("SELECT c.text FROM checks c JOIN tasks t ON c.task_id = t.id "
                                               "WHERE t.requirement_id = ? AND c.status = 'active'", rid)]
        summary = self._requirement(rid)["summary"] or ""
        return self._human_words(rid) + [_norm(c) for c in checks] + [_norm(summary)]

    # --- system ---------------------------------------------------------------------------------

    def _begin_alignment(self, ctx) -> dict:
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        if req["status"] != "approved":
            raise RuleError(f"requirement {rid} is `{req['status']}`; alignment follows the person's approval")
        if self._one("SELECT 1 FROM alignments WHERE requirement_id = ?", rid):
            raise RuleError(f"requirement {rid} already has an alignment")
        if any(t["status"] != "todo" for t in self._active_tasks(rid)):
            raise RuleError("work has started; alignment comes before it")
        checks, summary = self._approved_state(rid)
        self.db.execute("INSERT INTO alignments (requirement_id, status, checks_digest, summary_digest, started) "
                        "VALUES (?, 'reviewer', ?, ?, ?)", (rid, checks, summary, time.time()))
        for t in self._active_tasks(rid):
            self.db.execute("INSERT INTO spec_revisions (task_id, rev, spec, author, reason, resolves, ts) VALUES "
                            "(?, 0, ?, 'planner', 'the plan as approved', '[]', ?)", (t["id"], t["spec"], time.time()))
        return {"requirement_id": rid, "status": "reviewer"}

    def _skip_alignment(self, ctx, reason: str) -> dict:
        """A small plan goes straight to work (see worth_aligning). Recorded, so start_work knows."""
        rid = self._req_of(ctx)
        checks, summary = self._approved_state(rid)
        self.db.execute("INSERT INTO alignments (requirement_id, status, checks_digest, summary_digest, started, "
                        "ended) VALUES (?, 'skipped', ?, ?, ?, ?)", (rid, checks, summary, time.time(), time.time()))
        return {"requirement_id": rid, "status": "skipped", "reason": reason}

    # --- read -----------------------------------------------------------------------------------

    def _get_plan(self, ctx) -> dict:
        rid = self._req_of(ctx)
        req = self._requirement(rid)
        a = self._one("SELECT * FROM alignments WHERE requirement_id = ?", rid)
        parts = []
        for t in self._active_tasks(rid):
            checks = self._all("SELECT id, text, source FROM checks WHERE task_id = ? AND status = 'active' "
                               "ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)", t["id"])
            for c in checks:
                c["criteria"] = [j["text"] for j in self._criteria(c["id"])]
            parts.append({"task_id": t["id"], "title": t["title"], "files": json.loads(t["files"]),
                          "depends_on": json.loads(t["depends_on"] or "[]"), "acceptance_checks": checks,
                          "spec_revision": self._one("SELECT MAX(rev) AS r FROM spec_revisions WHERE task_id = ?",
                                                     t["id"])["r"], "spec": t["spec"]})
        points = self._all("SELECT id, task_id, check_id, kind, text, spec_quote, proposal, pass, status, reply, "
                           "objection FROM align_points WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS "
                           "INTEGER)", rid)
        return {"requirement": {"id": rid, "text": req["text"]},
                "approved_summary": req["summary"],
                "human_answers": self._answers(rid, None, every=True),
                "alignment": dict(a) if a else None, "points": points, "parts": parts}

    # --- reviewer -------------------------------------------------------------------------------

    def _propose_criterion(self, ctx, check_id: str, criterion: str) -> dict:
        rid, a = self._turn(ctx, "reviewer")
        if a["reviewer_passes"] >= 1:
            raise RuleError("in your second pass you may only object to the planner's decisions (object_point)")
        check = self._plan_check(rid, check_id)
        criterion = criterion.strip()
        if not criterion or len(criterion) > MAX_CRITERION:
            raise RuleError(f"a criterion is 1 to {MAX_CRITERION} characters")
        if self._one("SELECT 1 FROM align_points WHERE requirement_id = ? AND check_id = ? AND kind = 'criterion'",
                     rid, check_id):
            raise RuleError(f"you already proposed a criterion for {check_id}; one per check")
        pid = self._next_id("A", "align_points")
        self.db.execute("INSERT INTO align_points (id, requirement_id, task_id, check_id, kind, text, proposal, pass, "
                        "status) VALUES (?,?,?,?, 'criterion', ?, ?, 1, 'open')",
                        (pid, rid, check["task_id"], check_id, criterion, criterion))
        return {"point_id": pid, "status": "open"}

    def _flag_point(self, ctx, kind: str, check_id: str, text: str, proposal: str, spec_quote: str = "") -> dict:
        rid, a = self._turn(ctx, "reviewer")
        if a["reviewer_passes"] >= 1:
            raise RuleError("in your second pass you may only object to the planner's decisions (object_point)")
        if kind not in POINT_KINDS:
            raise RuleError(f"`kind` is one of {', '.join(POINT_KINDS)}")
        check = self._plan_check(rid, check_id)
        if not text.strip() or not proposal.strip():
            raise RuleError("say what the problem is (`text`) and what you propose instead (`proposal`)")
        task = self._task(check["task_id"])
        if kind == "conflict":
            quote = spec_quote.strip()
            if len(_norm(quote)) < 8 or _norm(quote) not in _norm(task["spec"]):
                raise RuleError("a conflict quotes the spec: copy at least 8 characters of the passage exactly "
                                f"from the spec of {task['id']} into `spec_quote`")
        pid = self._next_id("A", "align_points")
        self.db.execute("INSERT INTO align_points (id, requirement_id, task_id, check_id, kind, text, spec_quote, "
                        "proposal, pass, status) VALUES (?,?,?,?,?,?,?,?, 1, 'open')",
                        (pid, rid, task["id"], check_id, kind, text.strip(), spec_quote.strip() or None,
                         proposal.strip()))
        return {"point_id": pid, "status": "open"}

    def _object_point(self, ctx, point_id: str, reason: str) -> dict:
        rid, a = self._turn(ctx, "reviewer")
        if a["reviewer_passes"] < 1:
            raise RuleError("objections come in your second pass, after the planner has decided")
        p = self._point(rid, point_id)
        if p["objection"]:
            raise RuleError(f"{point_id} was objected to once already")
        if p["status"] not in ("kept", "adopted", "superseded"):
            raise RuleError(f"{point_id} is `{p['status']}`; only a decided point can be objected to")
        if not reason.strip():
            raise RuleError("say why the decision would make you judge differently")
        self.db.execute("UPDATE align_points SET status = 'objected', objection = ? WHERE id = ?",
                        (reason.strip(), point_id))
        return {"point_id": point_id, "status": "objected"}

    # --- planner --------------------------------------------------------------------------------

    def _decide_point(self, ctx, point_id: str, decision: str, reply: str, criterion: str = "", quote: str = "",
                      question: str = "", options: list[str] | None = None) -> dict:
        rid, a = self._turn(ctx, "planner")
        p = self._point(rid, point_id)
        if p["status"] not in ("open", "objected"):
            raise RuleError(f"{point_id} is `{p['status']}`; it was decided already")
        if decision not in DECISIONS:
            raise RuleError(f"`decision` is one of {', '.join(DECISIONS)}")
        if not reply.strip():
            raise RuleError("`reply` says what you decided and why, for the reviewer and the implementer")
        result = {"point_id": point_id}
        if decision == "adopt":
            text = criterion.strip() or (p["proposal"] or "")
            jid = self._attach(p["check_id"], text, "planner", point_id,
                               "base" if p["kind"] == "criterion" else point_id)
            status = "adopted"
            result["criterion_id"] = jid
            if p["kind"] == "conflict":
                result["note"] = ("A conflict you adopt needs a spec revision that resolves it (revise_spec with "
                                  f"resolves=[\"{point_id}\"]) before you finish your pass.")
        elif decision == "keep":
            q = _norm(quote)
            if len(q) < store_mod.MIN_QUOTE or not any(q in w for w in self._words_or_checks(rid)):
                raise RuleError("keeping the plan as written rests on what the person approved: quote, exactly, the "
                                "check or the person's words it rests on (at least 4 characters)")
            status = "kept"
            if p["kind"] == "criterion" and not self._base(p["check_id"]):
                result["note"] = f"{p['check_id']} still has no criterion; set_criterion gives it one"
        else:
            opts = [o for o in options or [] if o.strip()]
            if not question.strip() or len(opts) < 2:
                raise RuleError("ask the person in plain words, with at least two options, about what they will "
                                "get, not how it is built")
            did = self._raise_decision(rid, None, ctx.actor, question.strip(), opts)
            self.db.execute("UPDATE alignments SET status = 'asking', decision_id = ? WHERE requirement_id = ?",
                            (did, rid))
            self.db.execute("UPDATE align_points SET decision_id = ? WHERE id = ?", (did, point_id))
            status = "asked"
            result["decision_id"] = did
        self.db.execute("UPDATE align_points SET status = ?, reply = ?, quote = ?, decided_pass = ? WHERE id = ?",
                        (status, reply.strip(), quote.strip() or None, a["planner_passes"] + 1, point_id))
        result["status"] = status
        return result

    def _set_criterion(self, ctx, check_id: str, criterion: str, reason: str) -> dict:
        rid, _ = self._turn(ctx, "planner")
        self._plan_check(rid, check_id)
        if not reason.strip():
            raise RuleError("say why")
        return {"criterion_id": self._attach(check_id, criterion, "planner", None), "check_id": check_id}

    def _revise_spec(self, ctx, part: str, old: str, new: str, reason: str, resolves: list[str]) -> dict:
        """One exact edit of one part's spec (`part` is its task id; `task_id` is bound by the session). The
        spec is the only thing alignment may rewrite."""
        rid, _ = self._turn(ctx, "planner")
        task_id = part
        task = self._task(task_id)
        if task["requirement_id"] != rid or task["status"] == "void":
            raise RuleError(f"{task_id} is not a part of this plan")
        if not old or task["spec"].count(old) != 1:
            raise RuleError(f"`old` must be copied exactly from the current spec of {task_id} and occur in it once "
                            f"(found {task['spec'].count(old) if old else 0} times); get_plan shows the current spec")
        if old == new:
            raise RuleError("`new` is the same as `old`")
        if not reason.strip():
            raise RuleError("say why")
        for pid in resolves:
            self._point(rid, pid)
        spec = task["spec"].replace(old, new, 1)
        rev = self._one("SELECT MAX(rev) AS r FROM spec_revisions WHERE task_id = ?", task_id)["r"] + 1
        self.db.execute("INSERT INTO spec_revisions (task_id, rev, spec, author, reason, resolves, ts) VALUES "
                        "(?,?,?, 'planner', ?, ?, ?)", (task_id, rev, spec, reason.strip(), json.dumps(resolves),
                                                        time.time()))
        self.db.execute("UPDATE tasks SET spec = ? WHERE id = ?", (spec, task_id))
        return {"task_id": task_id, "spec_revision": rev}

    # --- both -----------------------------------------------------------------------------------

    def _finish_pass(self, ctx) -> dict:
        role = ctx.role
        rid, a = self._turn(ctx, role)
        if role == "reviewer":
            if a["reviewer_passes"] == 0:
                missing = [c["id"] for t in self._active_tasks(rid)
                           for c in self._all("SELECT id FROM checks WHERE task_id = ? AND status = 'active'", t["id"])
                           if not self._one("SELECT 1 FROM align_points WHERE check_id = ? AND kind = 'criterion' "
                                            "AND requirement_id = ?", c["id"], rid)]
                if missing:
                    raise RuleError("say how you will judge every check before you finish: no criterion yet for "
                                    + ", ".join(missing))
            objected = self._one("SELECT COUNT(*) AS n FROM align_points WHERE requirement_id = ? AND status = "
                                 "'objected'", rid)["n"]
            flags = self._one("SELECT COUNT(*) AS n FROM align_points WHERE requirement_id = ? AND kind != 'criterion'",
                              rid)["n"]
            # A second pass that objects to nothing ends the alignment: the planner has nothing left to decide.
            # So does a first pass that raised no ambiguity or conflict: its criteria hold as proposed and no
            # planner session is spent (the cost question: the reviewer's pass alone took under a minute).
            if a["reviewer_passes"] == 0 and not flags:
                for p in self._all("SELECT * FROM align_points WHERE requirement_id = ? AND status = 'open'", rid):
                    self._attach(p["check_id"], p["proposal"], "reviewer", p["id"])
                    self.db.execute("UPDATE align_points SET status = 'adopted', reply = 'adopted by default' "
                                    "WHERE id = ?", (p["id"],))
                status = "done"
            else:
                status = "done" if a["reviewer_passes"] >= 1 and not objected else "planner"
            self.db.execute("UPDATE alignments SET status = ?, reviewer_passes = reviewer_passes + 1, ended = ? "
                            "WHERE requirement_id = ?", (status, time.time() if status == "done" else None, rid))
            return {"status": status}
        # Silence is consent on criteria: a criterion the planner did not decide holds as the reviewer wrote it.
        # Ambiguities and conflicts need an explicit decision.
        for p in self._all("SELECT * FROM align_points WHERE requirement_id = ? AND kind = 'criterion' AND status = "
                           "'open'", rid):
            held = self._base(p["check_id"])
            if held:  # the planner gave this check a criterion of its own: the reviewer may object once
                status, reply = "superseded", "the planner set its own criterion"
            else:
                self._attach(p["check_id"], p["proposal"], "reviewer", p["id"])
                status, reply = "adopted", "adopted by default"
            self.db.execute("UPDATE align_points SET status = ?, reply = ?, decided_pass = ? WHERE id = ?",
                            (status, reply, a["planner_passes"] + 1, p["id"]))
        undecided = [p["id"] for p in self._all("SELECT id FROM align_points WHERE requirement_id = ? AND status IN "
                                                "('open', 'objected')", rid)]
        if undecided:
            raise RuleError("decide every point first: " + ", ".join(undecided))
        resolved = {pid for r in self._all("SELECT resolves FROM spec_revisions s JOIN tasks t ON s.task_id = t.id "
                                           "WHERE t.requirement_id = ?", rid) for pid in json.loads(r["resolves"])}
        unresolved = [p["id"] for p in self._all("SELECT id FROM align_points WHERE requirement_id = ? AND kind = "
                                                 "'conflict' AND status = 'adopted'", rid) if p["id"] not in resolved]
        if unresolved:
            raise RuleError("these conflicts are adopted but the spec still says the opposite; revise_spec with "
                            "`resolves` naming them: " + ", ".join(unresolved))
        passes = a["planner_passes"] + 1
        kept = self._one("SELECT COUNT(*) AS n FROM align_points WHERE requirement_id = ? AND status IN ('kept', "
                         "'superseded') AND objection IS NULL", rid)["n"]
        # The reviewer gets a second word only on what the planner kept, and only once; the planner's last pass
        # is final (round limit).
        if kept and a["reviewer_passes"] < ALIGN_PASSES and passes < ALIGN_PASSES:
            status = "reviewer"
        else:
            status = "done"
        self.db.execute("UPDATE alignments SET status = ?, planner_passes = ?, ended = ? WHERE requirement_id = ?",
                        (status, passes, time.time() if status == "done" else None, rid))
        return {"status": status}

    # --- what changes for the rest of the work ----------------------------------------------------

    def _answer_decision(self, ctx, decision_id: str, choice: int, note: str = "", new_check: str = "") -> dict:
        """A person's answer to an alignment question goes back to the planner, who adopts or keeps the
        point in its light (the answer is in human_answers, the person's own words)."""
        result = super()._answer_decision(ctx, decision_id, choice, note, new_check)
        a = self._one("SELECT * FROM alignments WHERE decision_id = ? AND status = 'asking'", decision_id)
        if a and result.get("requirement_status") != "aborted":
            self.db.execute("UPDATE align_points SET status = 'open' WHERE decision_id = ? AND status = 'asked'",
                            (decision_id,))
            self.db.execute("UPDATE alignments SET status = 'planner', decision_id = NULL WHERE requirement_id = ?",
                            (a["requirement_id"],))
        return result

    def fingerprint(self, rid: str, task_id: str | None = None) -> str:
        """v0.1's fingerprint plus the alignment's state, so an alignment session that moved it counts as
        progress. Without this the real probe's two alignment sessions both counted as stalls and the store
        asked the person whether the work was stuck (results/align-pomo-p1.json, decision Q-2)."""
        base = super().fingerprint(rid, task_id)
        a = self._one("SELECT status, reviewer_passes, planner_passes FROM alignments WHERE requirement_id = ?", rid)
        if a is None:
            return base
        n = self._one("SELECT COUNT(*) AS n, COUNT(reply) AS r FROM align_points WHERE requirement_id = ?", rid)
        return base + "|align:" + json.dumps([a["status"], a["reviewer_passes"], a["planner_passes"], n["n"], n["r"]])

    def _start_work(self, ctx) -> dict:
        task = self._task(ctx.task_id)
        a = self._one("SELECT status FROM alignments WHERE requirement_id = ?", task["requirement_id"])
        if a is not None and a["status"] not in ("done", "skipped"):
            raise RuleError(f"the plan is still being aligned (`{a['status']}`); work starts after it")
        return super()._start_work(ctx)

    def _get_task(self, ctx) -> dict:
        """v0.1's view plus each check's aligned criterion and the spec's revision history."""
        view = super()._get_task(ctx)
        for c in view["acceptance_checks"]:
            texts = [j["text"] for j in self._criteria(c["id"])]
            if texts:
                c["criteria"] = texts
        revs = self._all("SELECT rev, reason FROM spec_revisions WHERE task_id = ? AND rev > 0 ORDER BY rev",
                         view["task"]["id"])
        if revs:
            view["task"]["spec_revisions"] = revs
        return view


# --- the tool surface ---------------------------------------------------------------------------

READ = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
STR = {"type": "string"}


def _tool(name, description, properties=None, required=(), annotations=WRITE):
    return {"name": name, "description": description, "annotations": annotations,
            "inputSchema": {"type": "object", "properties": properties or {}, "required": list(required),
                            "additionalProperties": False}}


TOOLS = {
    "get_plan": _tool(
        "get_plan", "Read the plan the person approved: their requirement, the summary they approved it from, every "
        "part's spec and acceptance checks (with the criterion each check has so far), and every point raised in "
        "this alignment with its decision. Call this first.", annotations=READ),
    "propose_criterion": _tool(
        "propose_criterion", "Say how you will judge one acceptance check when you review the work: the concrete "
        "rule, the situations you will try, what counts as passing. One per check; every check needs one before you "
        "finish. It is added beside the check, never replaces it.",
        {"check_id": STR, "criterion": {**STR, "description": "One rule for this check, at most 800 characters."}},
        ("check_id", "criterion")),
    "flag_point": _tool(
        "flag_point", "Raise one point the planner must decide before work starts. `ambiguity`: the check can be "
        "read in two ways that lead to different code. `conflict`: the spec prescribes something you would report "
        "as a defect against this check, read as the person meant it; copy the passage of the spec exactly into "
        "`spec_quote`. Say what you propose instead.",
        {"kind": {"type": "string", "enum": list(POINT_KINDS)}, "check_id": STR, "text": STR, "proposal": STR,
         "spec_quote": STR}, ("kind", "check_id", "text", "proposal")),
    "object_point": _tool(
        "object_point", "Second pass only: object, once, to a decision the planner made on one of your points, if "
        "it would still make you report a defect. Nothing new can be raised in this pass.",
        {"point_id": STR, "reason": STR}, ("point_id", "reason")),
    "decide_point": _tool(
        "decide_point", "Decide one point. `adopt`: the reviewer's proposal holds (pass `criterion` to reword it); "
        "a conflict you adopt also needs revise_spec. `keep`: the plan stays as written; quote exactly the check or "
        "the person's words your decision rests on. `ask_person`: only when the point would change what the person "
        "gets; ask in plain words with at least two options, and the work waits for the answer.",
        {"point_id": STR, "decision": {"type": "string", "enum": list(DECISIONS)}, "reply": STR, "criterion": STR,
         "quote": STR, "question": STR, "options": {"type": "array", "items": STR}},
        ("point_id", "decision", "reply")),
    "set_criterion": _tool(
        "set_criterion", "Give a check the criterion it will be judged by, in your own words; it replaces any "
        "earlier criterion of that check, never the check itself.",
        {"check_id": STR, "criterion": STR, "reason": STR}, ("check_id", "criterion", "reason")),
    "revise_spec": _tool(
        "revise_spec", "Edit one part's spec (`part` is its id, e.g. T-1): replace `old`, copied exactly from the current spec and found there "
        "once, with `new`. The history is kept. Name the points it resolves.",
        {"part": STR, "old": STR, "new": STR, "reason": STR, "resolves": {"type": "array", "items": STR}},
        ("part", "old", "new", "reason", "resolves")),
    "finish_pass": _tool(
        "finish_pass", "End your pass of the alignment. The reviewer's first pass needs a criterion for every check; "
        "the planner's needs every ambiguity and conflict decided and every adopted conflict resolved in the spec "
        "(a criterion it leaves undecided holds as the reviewer proposed it)."),
}
BY_ROLE = {"reviewer": ["get_plan", "propose_criterion", "flag_point", "object_point", "finish_pass"],
           "planner": ["get_plan", "decide_point", "set_criterion", "revise_spec", "finish_pass"]}

# --- prompts ------------------------------------------------------------------------------------

sys.path.insert(0, ROOT)
from freehands import prompts  # noqa: E402

ALIGN_REVIEW = (
    "You are the reviewer agent in a multi-agent workflow. " + prompts.COMMON + " A person has approved a plan, "
    "and before any code is written you align with the planner on how the work will be judged. Call get_plan "
    "first. There is no code yet: do not look for it, read only the plan. You will review the finished work later "
    "against these acceptance checks, probing the cases a real user of this requirement runs into and reading "
    "each check as the person who asked for the work meant it. For every acceptance check call propose_criterion once: the concrete rule you will judge it by and "
    "the situations you will try. Then call flag_point for each place where (a) a check can be read in two ways "
    "that lead to different code (`ambiguity`), or (b) the spec prescribes a behaviour you would report as a defect "
    "against a check (`conflict`): for each behaviour the spec prescribes, follow it through the situations a real "
    "user of this kind of product runs into, and flag where the outcome would break a check. Flag only what would change the code or your "
    "verdict; do not flag wording, style or extreme inputs no user gives. Then call finish_pass.")

ALIGN_REVIEW_2 = (
    "You are the reviewer agent in a multi-agent workflow. " + prompts.COMMON + " You raised points on a plan "
    "before work starts, and the planner has decided them. Call get_plan. For each point the planner kept or "
    "adopted in a way that would still make you report a defect when you review the work, call object_point once "
    "with your reason; accept the rest by saying nothing. Then call finish_pass.")

ALIGN_PLAN = (
    "You are the planner agent in a multi-agent workflow. " + prompts.COMMON + " A person approved your plan. "
    "Before work starts, the reviewer who will judge the work has said how it will judge each acceptance check and "
    "raised points where a check is ambiguous or where your spec prescribes something it would report as a defect. "
    "Call get_plan. Decide every point with decide_point: adopt it when the reviewer reads the check as the person "
    "meant it (reword the criterion if needed); for an adopted conflict, call revise_spec to change the passage "
    "the reviewer quoted, so that the spec and the check agree; a criterion you leave undecided holds as the "
    "reviewer wrote it; keep the plan as written only when the check, read "
    "as the person meant it, supports you, and quote it; ask_person only if the point would change what the person "
    "gets compared with the summary they approved. You may not change any check or the summary; a criterion adds "
    "the rule a check is judged by, a spec revision says how to build it. Then call finish_pass.")

# What the implementer and every later reviewer are told, on top of today's prompts.
IMPLEMENT_ADD = (" An acceptance check may carry `criteria`: the rules the reviewer will judge it by, agreed with "
                 "the planner before work started. Build to them. Where the spec and a criterion disagree, the criterion "
                 "wins; `spec_revisions` lists the changes the alignment made to the spec.")
REVIEW_ADD = (" An acceptance check may carry `criteria`: the rules you and the planner agreed on before work "
              "started. Judge the check by them: report a defect when the work breaks one, and do not report as a "
              "defect what they say passes. Where a check has no criteria, judge it as usual.")
IMPLEMENT = prompts.IMPLEMENT + IMPLEMENT_ADD
REVIEW = prompts.REVIEW.replace(" For each defect whose status", REVIEW_ADD + " For each defect whose status", 1)


# --- seeding a store from an archived plan (tests and the probe) --------------------------------

def seed(s: AlignStore, plan: dict, approve: bool = True) -> str:
    """Put an archived plan into a fresh store as its planner made it, with the person's answers, and
    approve it as the person did. Returns the requirement id."""
    rid = s.act("person", "human", "submit_requirement", text=plan["requirement"])["requirement_id"]
    for a in plan.get("human_answers") or []:
        options = [o for o in json.loads(a["options"]) if o != store_mod.ABORT_OPTION]
        did = s.act("planner", "planner", "escalate", requirement_id=rid, question=a["question"],
                    options=options)["decision_id"]
        s.act("person", "human", "answer_decision", decision_id=did, choice=options.index(a["choice"]),
              note=a.get("note") or "")
    tasks = [{k: t[k] for k in ("name", "title", "spec", "files", "checks", "depends_on", "review_first")}
             for t in plan["tasks"]]
    s.act("planner", "planner", "create_plan", requirement_id=rid, summary=plan["summary"], tasks=tasks)
    if approve:
        s.act("person", "human", "approve_plan", requirement_id=rid)
    return rid
