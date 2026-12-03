"""Prototype of v0.2 direction 3: after delivery, room for the person to accept or send the work back.

No edit to freehands/: everything here subclasses or wraps it at run time, like fixes.py and limits_server.py.
`install()` points the scheduler, the command line, the fake harness and the MCP server at these classes.

Requirement lifecycle (option a, a new state between approved and delivered):

    approved --write_report--> awaiting_acceptance --accept_delivery (person)--> delivered   (terminal, as today)
                                    |      ^
                       send_back    |      |  split_feedback (planner: "this is a new requirement";
                       (person,     v      |  the person's words become a new requirement, verbatim)
                       verbatim)  approved + open feedback
                                    |
                     system: refresh the requirement branch from main, recorded as a change
                     planner (purpose `intake`): file_feedback -> the integration task goes merged -> rework
                                    |
                     the existing integration loop: implement -> review -> accepted -> merged into main -> report

Frozen checks (design 5.5): the planner never writes a check. The person's words become one check of source
`human`, copied verbatim by the store (as an answer's `new_check` does); the planner only files defects, each
citing that check or an existing one, each quoting the person's words of this send-back, verbatim.

Queue (design R12): a requirement awaiting acceptance holds its files, like one in flight: another requirement on
the same files waits for the person; one on other files goes on. Silence is not consent: nothing accepts by
itself unless `acceptance.auto_accept_s` is configured (off by default).

Run the tests:  python3 -m unittest spike/v02/test_acceptance.py -v
Git probe on a clone of a real FreeHands repository:  python3 spike/v02/acceptance.py git-probe <repo> <scratch>
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for p in (ROOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from freehands import cli, gitops, prompts, scheduler as sched_mod, store as store_mod, tools  # noqa: E402
from freehands.adapters import fake  # noqa: E402
from freehands.scheduler import SYS, Scheduler, overlap  # noqa: E402
from freehands.store import EXTRA_ROUNDS, RuleError, Store, _norm  # noqa: E402
from freehands.web import timeline  # noqa: E402

AWAITING = "awaiting_acceptance"
MAX_SEND_BACKS = 3  # send-backs that lead to rework, per requirement (`config acceptance.max_send_backs`)
FAKE_SELF = os.path.join(HERE, "acceptance_fake.py")
SERVER = os.path.join(HERE, "acceptance_server.py")

FEEDBACK = """
CREATE TABLE IF NOT EXISTS feedback (
    note_id TEXT PRIMARY KEY REFERENCES notes(id), requirement_id TEXT NOT NULL REFERENCES requirements(id),
    status TEXT NOT NULL, refreshed INTEGER NOT NULL DEFAULT 0, check_id TEXT, defects TEXT,
    new_requirement TEXT, reason TEXT, report_n INTEGER NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS follows (requirement_id TEXT PRIMARY KEY, follows TEXT NOT NULL);
"""

NEW_ACTIONS = {"accept_delivery": {"human", "system"}, "send_back": {"human"}, "record_refresh": {"system"},
               "file_feedback": {"planner"}, "split_feedback": {"planner"}}


class AcceptanceStore(Store):
    def __init__(self, path: str):
        super().__init__(path)
        self.db.executescript(FEEDBACK)

    # --- helpers ----------------------------------------------------------------------------

    def open_feedback(self, rid: str) -> dict | None:
        row = self._one("SELECT f.*, n.text FROM feedback f JOIN notes n ON n.id = f.note_id WHERE "
                        "f.requirement_id = ? AND f.status = 'open'", rid)
        return dict(row) if row else None

    def feedback(self, rid: str) -> list[dict]:
        return self._all("SELECT f.*, n.text FROM feedback f JOIN notes n ON n.id = f.note_id WHERE "
                         "f.requirement_id = ? ORDER BY f.ts", rid)

    def send_backs_left(self, rid: str) -> int:
        cap = int(self.config("acceptance.max_send_backs", str(MAX_SEND_BACKS)))
        used = self._one("SELECT COUNT(*) AS n FROM feedback WHERE requirement_id = ? AND status IN "
                         "('open', 'filed')", rid)["n"]
        return max(0, cap - used)

    def reports(self, rid: str) -> int:
        return sum(1 for e in self._all("SELECT detail FROM events WHERE action = 'write_report' AND ok = 1")
                   if json.loads(e["detail"]).get("requirement") == rid)

    def _rework_task(self, rid: str) -> dict:
        """The task a send-back reopens: the integration task of a plan, or v0.1's single task."""
        tasks = self._active_tasks(rid)
        integ = [t for t in tasks if t["kind"] == "integration"]
        return integ[0] if integ else tasks[-1]

    # --- the person -------------------------------------------------------------------------

    def _accept_delivery(self, ctx, note: str = "") -> dict:
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != AWAITING:
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a delivered requirement waiting for you "
                            "can be accepted")
        if note.strip():
            self.db.execute("INSERT INTO notes (id, requirement_id, kind, text, ts) VALUES (?,?, 'accept', ?, ?)",
                            (self._next_id("N", "notes"), rid, note, time.time()))
        self.db.execute("UPDATE requirements SET status = 'delivered' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "delivered", "by": ctx.role}

    def _send_back(self, ctx, text: str) -> dict:
        """The person's words on what is wrong, stored verbatim; the work reopens in the same requirement."""
        rid = ctx.requirement_id
        req = self._requirement(rid)
        if req["status"] != AWAITING:
            raise RuleError(f"requirement {rid} is `{req['status']}`; only a delivered requirement waiting for you "
                            "can be sent back")
        if not text.strip():
            raise RuleError("say what is wrong; the planner reads exactly what you write")
        if self.send_backs_left(rid) <= 0:
            raise RuleError(f"{rid} was sent back {self.config('acceptance.max_send_backs', str(MAX_SEND_BACKS))} "
                            "times already. Accept it as it is and submit what you wrote as a new requirement.")
        nid = self._next_id("N", "notes")
        now = time.time()
        self.db.execute("INSERT INTO notes (id, requirement_id, kind, text, ts) VALUES (?,?, 'rework', ?, ?)",
                        (nid, rid, text, now))  # exactly as typed
        self.db.execute("INSERT INTO feedback (note_id, requirement_id, status, report_n, ts) VALUES (?,?, 'open', ?, ?)",
                        (nid, rid, self.reports(rid), now))
        self.db.execute("UPDATE requirements SET status = 'approved' WHERE id = ?", (rid,))
        return {"requirement_id": rid, "status": "approved", "note_id": nid, "left": self.send_backs_left(rid)}

    # --- the system -------------------------------------------------------------------------

    def _record_refresh(self, ctx, sha: str) -> dict:
        """The requirement branch with main merged in, before rework: registered as a change, so the next
        commit starts from it (commit_submission resets the branch to the latest change)."""
        rid = ctx.requirement_id
        fb = self.open_feedback(rid)
        if not fb:
            raise RuleError(f"{rid} has no feedback waiting")
        task = self._rework_task(rid)
        latest = self._one("SELECT sha FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER) DESC "
                           "LIMIT 1", task["id"])
        cid = None
        if latest is None or latest["sha"] != sha:
            cid = self._next_id("CH", "changes")
            self.db.execute("INSERT INTO changes (id, task_id, sha, round, summary, author, submission, ignored) "
                            "VALUES (?,?,?,?, 'main merged in before rework', 'system', ?, '[]')",
                            (cid, task["id"], sha, task["round"], f"{task['id']}.refresh.{fb['note_id']}"))
        self.db.execute("UPDATE feedback SET refreshed = 1 WHERE note_id = ?", (fb["note_id"],))
        return {"change_id": cid, "task_id": task["id"]}

    # --- the planner ------------------------------------------------------------------------

    def _intake_task(self, ctx) -> tuple[dict, dict]:
        task = self._task(ctx.task_id)
        rid = task["requirement_id"]
        fb = self.open_feedback(rid)
        if not fb:
            raise RuleError("no words from the person wait to be taken in")
        if task["id"] != self._rework_task(rid)["id"]:
            raise RuleError("feedback is filed on the task that reviews the whole")
        if task["status"] != "merged":
            raise RuleError(f"task {task['id']} is `{task['status']}`")
        return task, fb

    def _file_feedback(self, ctx, defects: list[dict]) -> dict:
        """Turn the person's words into defects on the task that reviews the whole, which goes back to rework.
        The planner writes no check: `check_id` `person` is the person's words themselves, stored by the store as
        one check of source `human`; any other id must be an active check of the task."""
        task, fb = self._intake_task(ctx)
        if not defects:
            raise RuleError("file at least one defect, or call split_feedback if the words ask for something new")
        words = _norm(fb["text"])
        known = {c["id"] for c in self._checks_of(task)}
        files = self._task_files(task)
        person_check = fb["check_id"]
        made = []
        for d in defects:
            check_id, file, summary, quote = (str(d.get(k, "")) for k in ("check_id", "file", "summary", "quote"))
            q = _norm(quote)
            if len(q) < store_mod.MIN_QUOTE or q not in words:
                raise RuleError("each defect quotes the person's words of this send-back, copied exactly "
                                f"(at least {store_mod.MIN_QUOTE} characters)")
            if not store_mod.owns(files, file):
                raise RuleError(f"{file} is not a file of this requirement: {files}. If the person asks for something "
                                "outside it, call split_feedback.")
            if not summary.strip():
                raise RuleError("say what is wrong and how to see it")
            if check_id == "person":
                if person_check is None:
                    person_check = self._next_id("C", "checks")
                    self.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?,?,?, 'human')",
                                    (person_check, task["id"], fb["text"]))  # verbatim, never the planner's words
                check_id = person_check
            elif check_id not in known:
                raise RuleError(f"{check_id} is not an acceptance check of {task['id']}; cite one, or `person` for "
                                "the person's own words. You cannot write new checks: the plan's checks are frozen.")
            latest = self._one("SELECT id FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER) DESC "
                               "LIMIT 1", task["id"])
            did = self._next_id("D", "defects")
            self.db.execute("INSERT INTO defects (id, task_id, change_id, check_id, file, summary, status) "
                            "VALUES (?,?,?,?,?,?, 'open')", (did, task["id"], latest["id"], check_id, file,
                                                             summary.strip()))
            made.append(did)
        rnd = task["round"] + 1
        limit = rnd + EXTRA_ROUNDS  # a fresh allowance per send-back; the planner may rule once again
        self.db.execute("UPDATE tasks SET status = 'rework', round = ?, round_limit = ?, ruling = 0, ruled = 0 "
                        "WHERE id = ?", (rnd, limit, task["id"]))
        self.db.execute("UPDATE feedback SET status = 'filed', check_id = ?, defects = ? WHERE note_id = ?",
                        (person_check, json.dumps(made), fb["note_id"]))
        return {"defects": made, "person_check": person_check, "round": rnd, "round_limit": limit}

    def _split_feedback(self, ctx, reason: str) -> dict:
        """The words ask for something new: they become a new requirement, verbatim, which is planned and
        approved like any other. This one waits for acceptance again."""
        task, fb = self._intake_task(ctx)
        if not reason.strip():
            raise RuleError("say in one sentence why this is a new requirement")
        rid = task["requirement_id"]
        new = self._next_id("R", "requirements")
        self.db.execute("INSERT INTO requirements (id, text, status, created) VALUES (?,?, 'draft', ?)",
                        (new, fb["text"], time.time()))
        self.db.execute("INSERT INTO follows (requirement_id, follows) VALUES (?, ?)", (new, rid))
        self.db.execute("UPDATE feedback SET status = 'split', new_requirement = ?, reason = ? WHERE note_id = ?",
                        (new, reason.strip(), fb["note_id"]))
        self.db.execute("UPDATE requirements SET status = ? WHERE id = ?", (AWAITING, rid))
        return {"new_requirement": new, "requirement_status": AWAITING}

    def _get_requirement(self, ctx) -> dict:
        view = super()._get_requirement(ctx)
        rid = view["requirement"]["id"]
        fb = self.open_feedback(rid)
        if fb:
            view["person_feedback"] = {"note_id": fb["note_id"], "text": fb["text"]}
        row = self._one("SELECT follows FROM follows WHERE requirement_id = ?", rid)
        if row:  # a new requirement split from another's send-back carries that one's context
            old = self._requirement(row["follows"])
            view["follows"] = {"id": old["id"], "text": old["text"], "plan_summary": old["summary"],
                               "report": old["report"]}
        return view

    def _write_report(self, ctx, text: str) -> dict:
        rid = self._req_of(ctx)
        if self._requirement(rid)["status"] == AWAITING:
            raise RuleError(f"requirement {rid} is delivered and waits for the person; its report is written")
        if self.open_feedback(rid):
            raise RuleError("the person's words on the last delivery are not taken in yet")
        result = super()._write_report(ctx, text)
        self.db.execute("UPDATE requirements SET status = ? WHERE id = ?", (AWAITING, rid))
        return {**result, "status": AWAITING}


class AcceptanceScheduler(Scheduler):
    """Drives the new states. Everything else is the v0.2 scheduler unchanged."""

    def _step(self, rid: str, n: int) -> str:
        req = self.store.requirement(rid)
        if req["status"] == AWAITING:
            return self._step_awaiting(rid, req, n)
        return super()._step(rid, n)

    def _step_awaiting(self, rid: str, req: dict, n: int) -> str:
        reports = self.store.reports(rid)
        key = ("awaiting", rid, reports)
        if key not in self.shown:
            self.say(f"step {n}: {rid} `{AWAITING}`")
            self.remove_trees(rid)  # nothing runs until the person answers, which may take days
        auto = self.store.config("acceptance.auto_accept_s")
        since = self.awaiting_since(rid)
        if auto and since is not None and time.time() - since >= float(auto):
            self.store.act(*SYS, "accept_delivery", requirement_id=rid, note="")
            self.say(f"  {rid}: nobody answered for {float(auto):.0f}s; accepted on the person's behalf (configured)")
            return "continue"
        self.show_once(key, lambda: self.say(
            f"  WAITING FOR A PERSON — {rid} is delivered (report {reports}); look at it, then\n"
            f"    accept with: freehands accept {rid}\n"
            f"    or send it back with: freehands rework {rid} --note WHAT-IS-WRONG "
            f"({self.store.send_backs_left(rid)} left)"))
        return "wait"

    def awaiting_since(self, rid: str) -> float | None:
        ts = [e["ts"] for e in self.store._all("SELECT ts, detail FROM events WHERE action IN ('write_report', "
                                               "'split_feedback') AND ok = 1")
              if json.loads(e["detail"]).get("requirement") == rid]
        return max(ts) if ts else None

    def remove_trees(self, rid: str) -> None:
        """Best effort, as at delivery: the branches stay, the worktrees go; rework adds them back."""
        trees = [self.paths.impl(t["id"]) for t in self.store._active_tasks(rid)]
        trees += [self.paths.review_part(t["id"]) for t in self.store._active_tasks(rid) if t["review_first"]]
        trees += [self.paths.impl(rid), self.paths.review_for(rid)]
        for path in trees:
            if os.path.exists(path):
                try:
                    gitops.remove_task_tree(self.paths.repo, path)
                except (gitops.GitError, OSError) as failure:
                    self.say(f"  could not remove the worktree {os.path.basename(path)}: {failure}")

    def _step_plan(self, rid: str, req: dict, n: int) -> str:
        fb = self.store.open_feedback(rid)
        if fb is None:
            return super()._step_plan(rid, req, n)
        self._line = f"step {n}: {rid} `{req['status']}`, the person sent it back ({fb['note_id']})"
        asked = self.store._open_on(rid, None)
        if asked:
            self.show_once(("decision", asked["id"]), lambda: self.show_decision(
                dict(asked, options=json.loads(asked["options"]))))
            return "wait"
        task = self.store._rework_task(rid)
        if not fb["refreshed"]:
            self._scope = None
            tree = self.req_tree(rid)  # the branch as it was delivered (its worktree went while it waited)
            if self.store.config("acceptance.refresh", "1") == "1":
                tip = gitops.merge_into(tree, self.main, f"Merge {self.main} into {self.branch(rid)} before rework")
            else:  # what reopening the task alone would do: rework on the branch as delivered
                tip = gitops.git(tree, "rev-parse", "HEAD")
            made = self.store.act(*SYS, "record_refresh", requirement_id=rid, sha=tip)
            self.say(f"  {self.branch(rid)} brought up to {self.main}: {tip[:10]}"
                     + (f" (recorded as {made['change_id']})" if made["change_id"] else " (already up to date)"))
            return "continue"
        if self.running(rid, "planner"):
            return "running"
        self.room("planner")
        self.review_at_change(rid, task["id"])
        self.start(rid, task["id"], "planner", "intake", self.paths.review_for(rid))
        return "started"

    def quiet(self, rid: str) -> str | None:
        if self.store.requirement(rid)["status"] == AWAITING:
            return "wait"
        return super().quiet(rid)

    def in_flight(self, rid: str) -> bool:
        if self.store.requirement(rid)["status"] == "approved" and self.store.open_feedback(rid):
            return True  # sent back: its branch leaves main again
        return super().in_flight(rid)

    def req_held_by(self, rid: str) -> str | None:
        """As the scheduler's own gate (design R12), and one more holder: a requirement on the same files that
        waits for the person's acceptance. Without that, a newer requirement merges into main on top of work
        the person may still send back, and the rework conflicts on the way back (test_acceptance.Conflict)."""
        if self.store.config("acceptance.hold", "1") == "1":
            mine = self.files_of(rid)
            for other in self.store.requirements():
                if other["id"] != rid and other["status"] == AWAITING and overlap(mine, self.files_of(other["id"])):
                    self.show_once(("held-accept", rid, other["id"]), lambda o=other["id"]: self.say(
                        f"  {rid} waits for you to accept {o} or send it back: they own the same files"))
                    return other["id"]
        return super().req_held_by(rid)

    def goal(self, rid: str, tid: str | None, purpose: str):
        if purpose == "report":  # the report now leads to the person's acceptance, not to `delivered`
            base, store = super().goal(rid, tid, purpose), AcceptanceStore(self.paths.db)
            return lambda: base() or store.requirement(rid)["status"] == AWAITING
        if purpose != "intake":
            return super().goal(rid, tid, purpose)
        store = AcceptanceStore(self.paths.db)

        def reached() -> bool:
            if store._one("SELECT 1 FROM decisions WHERE requirement_id = ? AND status = 'open' AND kind IS NULL",
                          rid):
                return True
            return store.open_feedback(rid) is None or store.requirement(rid)["status"] != "approved"
        return reached

    def finish(self, live, interrupted: bool = False) -> None:
        super().finish(live, interrupted)
        if live.purpose == "report" and self.store.requirement(live.rid)["status"] == AWAITING:
            self.say("\n=== delivery report ===\n" + self.store.requirement(live.rid)["report"])


# --- the planner's new session, its words and its tools ----------------------------------------

INTAKE = ("You are the planner agent, and the only one who talks to the person. The work was delivered and the "
          "person sent it back with their own words, `person_feedback` in get_requirement. " + prompts.COMMON
          + " Call get_requirement and get_task first, and read the files in the current directory, which hold the "
          "work as delivered. Decide one thing: do the words say that what was asked for is not met, or not met the "
          "way the person meant it, or do they ask for something new beyond the requirement? If something new, call "
          "split_feedback once with your reason; their words then become a new requirement that a person approves "
          "like any other. Otherwise call file_feedback once with every defect the words point to: one per root "
          "cause, each naming the file it is in, what is wrong and how to see it, and quoting the person's words it "
          "rests on, copied exactly. Cite the acceptance check it breaks, or `person` when only their words cover "
          "it; you cannot write new checks. Do not change any file and do not run shell commands.")

STR = {"type": "string"}
NEW_TOOLS = {
    "file_feedback": tools.tool(
        "file_feedback",
        "Turn the person's words on the delivered work into defects on the task that reviews the whole; it goes "
        "back to rework. One defect per root cause.",
        {"defects": {"type": "array", "minItems": 1, "items": {
            "type": "object", "additionalProperties": False, "required": ["check_id", "file", "summary", "quote"],
            "properties": {
                "check_id": {**STR, "description": "An acceptance check of the task, or `person` for the person's "
                                                   "own words of this send-back, which the system stores as a check."},
                "file": STR, "summary": {**STR, "description": "What is wrong and how to see it."},
                "quote": {**STR, "description": "The person's words this defect rests on, copied exactly from "
                                                "`person_feedback`."}}}}},
        ("defects",)),
    "split_feedback": tools.tool(
        "split_feedback",
        "Say the person's words ask for something new, beyond this requirement: they become a new requirement, "
        "verbatim, planned and approved like any other; this one waits for the person to accept it again.",
        {"reason": STR}, ("reason",)),
}


_INSTALLED = []


def install() -> None:
    """Point everything at the prototype, in this process. The MCP server process does the same itself
    (acceptance_server.py), and the fake harness process through acceptance_fake.py. Idempotent."""
    if _INSTALLED:
        return
    _INSTALLED.append(True)
    store_mod.ALLOWED.update(NEW_ACTIONS)
    tools.TOOLS.update(NEW_TOOLS)
    tools.BY_PURPOSE[("planner", "intake")] = ["get_requirement", "get_task", "file_feedback", "split_feedback",
                                               "escalate"]
    prompts.BY_PURPOSE["intake"] = INTAKE
    timeline.PURPOSE["intake"] = "读验收意见"
    timeline.DOING["intake"] = "读你的意见"
    sched_mod.Store = AcceptanceStore  # open_home, goal and progress make their connections from this name
    cli.Scheduler = AcceptanceScheduler
    fake.SELF = FAKE_SELF  # the fake harness starts the prototype's MCP server
    cli.parser = parser
    timeline.composer, timeline.conversation = composer, conversation


# --- the command line: accept and rework (design: the command line does all the page does) -----

def cmd_accept(args) -> int:
    store, _ = sched_mod.open_home(args.home)
    store.act(*cli.HUMAN, "accept_delivery", requirement_id=args.requirement, note=args.note or "")
    print(f"{args.requirement} accepted")
    return 0


def cmd_rework(args) -> int:
    store, _ = sched_mod.open_home(args.home)
    text = open(args.file, encoding="utf-8").read() if args.file else args.note
    result = store.act(*cli.HUMAN, "send_back", requirement_id=args.requirement, text=text or "")
    print(f"{args.requirement} sent back ({result['note_id']}); {result['left']} send-back(s) left. "
          "Run `freehands run` to have the planner take your words in.")
    return 0


_parser = cli.parser


def parser():
    p = _parser()
    sub = next(a for a in p._actions if a.dest == "command")
    s = sub.add_parser("accept", help="accept a delivered requirement")
    s.add_argument("requirement")
    s.add_argument("--note")
    s.set_defaults(func=cmd_accept)
    s = sub.add_parser("rework", help="send a delivered requirement back, saying what is wrong")
    s.add_argument("requirement")
    s.add_argument("--note")
    s.add_argument("--file")
    s.set_defaults(func=cmd_rework)
    return p



# --- the web page: what the composer offers, and what the conversation shows -------------------

_composer, _conversation = timeline.composer, timeline.conversation


def composer(store, rid, running: bool) -> dict:
    state = _composer(store, rid, running)
    if rid and state["mode"] in ("idle", "working") and store.requirement(rid)["status"] == AWAITING:
        acc = AcceptanceStore(store.path)
        try:
            return {"mode": "accept", "left": acc.send_backs_left(rid)}
        finally:
            acc.close()
    return state


def conversation(store, rid: str, auto: float | None = None) -> list[dict]:
    items = _conversation(store, rid, auto)
    row = store._one("SELECT follows FROM follows WHERE requirement_id = ?", rid) if store._one(
        "SELECT name FROM sqlite_master WHERE name = 'follows'") else None
    if row:  # split from another's send-back: no submit_requirement event, but the words are the person's
        req = store.requirement(rid)
        items.append({"id": f"r{rid}", "ts": req["created"], "order": req["created"], "kind": "requirement",
                      "who": "human", "text": req["text"], "follows": row["follows"]})
    for e in store.events():
        d = json.loads(e["detail"])
        if d.get("requirement") != rid or not e["ok"]:
            continue
        args, result = d.get("args") or {}, d.get("result") or {}
        base = {"id": f"e{e['n']}", "ts": e["ts"], "order": e["ts"]}
        if e["action"] == "send_back":
            items.append({**base, "kind": "rework", "who": "human", "text": args.get("text", "")})
        elif e["action"] == "accept_delivery":
            items.append({**base, "kind": "accepted", "who": "human" if e["role"] == "human" else "freehands",
                          "text": args.get("note", "")})
        elif e["action"] == "split_feedback":
            items.append({**base, "kind": "notice", "who": "freehands",
                          "text": f"你写的这段话是一条新需求，已经另起为 {result.get('new_requirement')}，"
                                  "它的计划会先给你确认。这一条还在等你验收。"})
    items.sort(key=lambda i: (i["order"], i["id"]))
    return items



# --- G1 (design 2): planned and unplanned interventions --------------------------------------------

def interventions(store: Store, rid: str) -> dict:
    """Planned: submit, plan approval or replan, acceptance or send-back. Unplanned (G1 counts only these):
    answers to questions, split by whether they came before the first delivery report or after a send-back,
    so the evaluation can tell what the person's own acceptance cost."""
    planned, unplanned_before, unplanned_after = {}, 0, 0
    first_report = None
    for e in store.events():
        d = json.loads(e["detail"])
        if d.get("requirement") != rid or not e["ok"]:
            continue
        if e["action"] == "write_report" and first_report is None:
            first_report = e["ts"]
        if e["role"] != "human":
            continue
        if e["action"] in ("submit_requirement", "approve_plan", "replan", "accept_delivery", "send_back"):
            planned[e["action"]] = planned.get(e["action"], 0) + 1
        elif e["action"] == "answer_decision":
            if first_report is None or e["ts"] < first_report:
                unplanned_before += 1
            else:
                unplanned_after += 1
    return {"planned": planned, "unplanned": unplanned_before + unplanned_after,
            "unplanned_after_delivery": unplanned_after, "send_backs": planned.get("send_back", 0)}


# --- a probe on a clone of a real FreeHands repository ---------------------------------------------

def git_probe(repo: str, scratch: str) -> dict:
    """On a clone (never the repository itself): where a rework branch starts once the requirement branch is in
    main, and whether a second merge works, with main unchanged and with main moved on by another requirement."""
    def g(cwd, *a):
        return subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True, check=True).stdout.strip()

    clone = os.path.join(scratch, "clone")
    subprocess.run(["git", "clone", "-q", "--no-local", repo, clone], check=True)
    out = {}
    heads = g(clone, "for-each-ref", "--format=%(refname:short) %(objectname:short)", "refs/remotes/origin")
    out["remote_heads"] = heads.splitlines()
    req = next(line.split()[0] for line in out["remote_heads"] if "/R-" in line)
    branch = req.removeprefix("origin/")
    g(clone, "checkout", "-q", "main")
    g(clone, "branch", "-q", branch, req)
    out["req_branch_is_main"] = g(clone, "rev-parse", branch) == g(clone, "rev-parse", "main")
    files = g(clone, "ls-tree", "-r", "--name-only", "main").splitlines()
    out["files_on_main"] = files
    target = next(f for f in files if f.endswith(".js") and "test" not in f)
    for moved in (False, True):
        tag = "main_moved" if moved else "main_same"
        g(clone, "checkout", "-q", "main")
        g(clone, "reset", "-q", "--hard", "origin/main")
        g(clone, "branch", "-q", "-f", branch, req)
        if moved:  # another requirement, on another file, merged into main while this one waited
            with open(os.path.join(clone, "OTHER.md"), "w") as f:
                f.write("another requirement\n")
            g(clone, "add", "OTHER.md")
            g(clone, "-c", "user.name=fh", "-c", "user.email=fh@local", "commit", "-q", "-m", "R-2 merged")
        tree = os.path.join(scratch, f"wt-{tag}")
        g(clone, "worktree", "add", "-q", tree, branch)
        start = g(tree, "rev-parse", "HEAD")
        refresh = subprocess.run(["git", "-C", tree, "-c", "user.name=fh", "-c", "user.email=fh@local", "merge", "-q",
                                  "--no-ff", "-m", "Merge main before rework", "main"], capture_output=True, text=True)
        with open(os.path.join(tree, target), "a") as f:
            f.write("\n// rework after the person's acceptance note\n")
        g(tree, "add", target)
        g(tree, "-c", "user.name=fh", "-c", "user.email=fh@local", "commit", "-q", "-m", "rework round")
        ff = subprocess.run(["git", "-C", clone, "merge", "-q", "--ff-only", branch], capture_output=True, text=True)
        out[tag] = {"rework_starts_at": start[:7], "refresh_rc": refresh.returncode,
                    "second_merge_ff_rc": ff.returncode, "main_after": g(clone, "log", "--oneline", "-3").splitlines()}
        g(clone, "worktree", "remove", "--force", tree)
    return out


def real_store_probe(src_home: str, src_repo: str, scratch: str, note: str) -> dict:
    """The send-back on a copy of a real delivered store and a clone of its repository, with fake agents (no
    model). The copy is taken with sqlite's backup, so the WAL is in it; the source is opened read only.
    The requirement is set to `awaiting_acceptance` as if the prototype had written its report."""
    import io
    import sqlite3

    from freehands.scheduler import Paths
    home, repo = os.path.join(scratch, "home"), os.path.join(scratch, "repo")
    os.makedirs(home)
    src = sqlite3.connect(f"file:{os.path.join(src_home, 'freehands.db')}?mode=ro", uri=True)
    dst = sqlite3.connect(os.path.join(home, "freehands.db"))
    src.backup(dst)
    dst.close()
    src.close()
    subprocess.run(["git", "clone", "-q", "--no-local", src_repo, repo], check=True)
    for ref in subprocess.run(["git", "-C", repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin"],
                              capture_output=True, text=True, check=True).stdout.split():
        name = ref.removeprefix("origin/")
        if name not in ("HEAD", "main", "origin"):
            subprocess.run(["git", "-C", repo, "branch", "-q", name, ref], check=True)
    install()
    store = AcceptanceStore(os.path.join(home, "freehands.db"))  # creates the prototype's tables in the copy
    store.set_config("repo", repo)
    for role in ("planner", "implementer", "reviewer"):
        store.set_config(f"harness.{role}", f"fake:acceptance_agents:{role}")
        store.db.execute("DELETE FROM config WHERE key IN (?, ?)", (f"model.{role}", f"effort.{role}"))
    rid = "R-1"
    integ = next(t for t in store._active_tasks(rid) if t["kind"] == "integration")
    before = {"status": store.requirement(rid)["status"], "integ": {k: integ[k] for k in ("id", "status", "round",
                                                                                        "round_limit")},
              "main": subprocess.run(["git", "-C", repo, "rev-parse", "--short", "main"], capture_output=True,
                                     text=True).stdout.strip()}
    store.db.execute("UPDATE requirements SET status = ? WHERE id = ?", (AWAITING, rid))
    sent = store.act(*cli.HUMAN, "send_back", requirement_id=rid, text=note)
    paths = Paths(home)
    paths.repo = repo
    out = io.StringIO()
    code = AcceptanceScheduler(store, paths, out=out).run(rid)
    integ = store.task(integ["id"])
    return {"before": before, "send_back": sent, "exit": code, "scheduler_output": out.getvalue().splitlines(),
            "after": {"status": store.requirement(rid)["status"],
                      "integ": {k: integ[k] for k in ("id", "status", "round", "round_limit")},
                      "checks_added": store._all("SELECT id, source, text FROM checks WHERE task_id = ? AND id NOT IN "
                                                 "(SELECT id FROM checks WHERE source = 'planner')", integ["id"]),
                      "defects_new": [d for d in store.defects(integ["id"]) if d["id"] not in
                                      ("D-1", "D-2", "D-3", "D-4")],
                      "changes": store._all("SELECT id, sha, round, author, summary FROM changes WHERE task_id = ?",
                                            integ["id"]),
                      "sessions_new": [(s["n"], s["purpose"], s["ok"]) for s in store.sessions(rid) if s["n"] > 11],
                      "main_log": subprocess.run(["git", "-C", repo, "log", "--oneline", "-4", "main"],
                                                 capture_output=True, text=True).stdout.splitlines(),
                      "g1": interventions(store, rid)}}


if __name__ == "__main__" and len(sys.argv) >= 4 and sys.argv[1] == "git-probe":
    print(json.dumps(git_probe(sys.argv[2], sys.argv[3]), ensure_ascii=False, indent=1))
if __name__ == "__main__" and len(sys.argv) >= 6 and sys.argv[1] == "real-store":
    print(json.dumps(real_store_probe(*sys.argv[2:6]), ensure_ascii=False, indent=1, default=str))
