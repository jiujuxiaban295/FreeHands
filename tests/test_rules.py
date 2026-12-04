"""Rule tests of freehands/store.py. No model, no harness, no git: only the store and its rules.

They cover every row of the precondition table in design 5.6 (as revised in Appendix C), every
cell of the role/action matrix in 5.7, the automatic rules (failed fixes, stalls, the round cap
and its ruling), the effects of a person's answers, and that all of it survives reopening the store.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from freehands.store import (ABORT_OPTION, EXTRA_ROUNDS, MAX_FAILED_FIXES, MAX_STALLS, ROUND_LIMIT, RuleError,
                             Store, owns)

REQ = "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。"
CHECKS = ["paginate returns the items of 1-based page `page`, `size` per page.",
          "paginate raises ValueError when page < 1 or size < 1."]
FILES = ["pager.py", "tests/"]
ACTOR = {"human": "person", "planner": "agy", "implementer": "dsh", "reviewer": "codex", "researcher": "dsh",
         "system": "scheduler"}
ROLES = tuple(ACTOR)

# Design 5.7, written out by hand so a drift in store.ALLOWED shows up here. Rows of the design
# table map to these actions; `get_requirement` and the session bookkeeping are not in the table
# and follow the code (planner reads its requirement; only the scheduler manages sessions). The
# automatic rules ("规则自动触发") raise decisions as the system, so `escalate` includes it.
DESIGN_MATRIX = {
    "submit_requirement": {"human"},
    "create_task": {"planner"},
    "create_plan": {"planner"},
    "create_integration": {"system"},
    "approve_plan": {"human"},
    "say": {"human"},  # v0.12, stage 3 (design 5.13): the conversation before the plan
    "start": {"human"},
    "reply": {"planner"},
    "get_conversation": {"planner", "system"},
    # v0.12, stage 4 (design 5.7, 5.14): the reviewer's scan of the code before the plan
    "begin_scan": {"system"},
    "report_scan": {"reviewer"},
    "skip_scan": {"system"},
    "end_scan": {"system"},
    "get_scan": {"planner", "system"},
    "get_requirement": {"planner", "reviewer", "researcher", "system"},  # the reviewer: in the plan check (design 5.10)
    "get_task": {"planner", "implementer", "reviewer", "system"},
    "start_work": {"system"},
    "record_change": {"system"},
    "merge": {"system"},
    "submit_change": {"implementer"},
    "mark_fixed": {"implementer"},
    "report_defect": {"reviewer"},
    "verify_fix": {"reviewer"},
    "finish_review": {"reviewer"},
    "dismiss_defect": {"planner"},
    "extend_rounds": {"planner"},
    "write_report": {"planner"},
    # v0.12, stages 1 and 2 (design 5.7, 5.12): only the planner asks the person; the others leave it a note
    "escalate": {"planner", "system"},
    "leave_note": {"implementer", "reviewer"},
    "rule_note": {"planner"},
    "system_note": {"system"},
    "hold_for_notes": {"system"},
    "set_check": {"planner"},
    "amend_plan": {"planner"},
    "accept_as_is": {"planner"},
    "answer_decision": {"human"},
    "begin_session": {"system"},
    "revoke_sessions": {"system"},
    "set_session_process": {"system"},
    "end_session": {"system"},
    "repair_pauses": {"system"},
    # Direction 3 (design 5.7, 5.9, 7.3)
    "accept_delivery": {"human", "system"},
    "send_back": {"human"},
    "reply_delivery": {"human"},
    "accept_for_person": {"planner"},
    "file_feedback": {"planner"},
    "propose_new_requirement": {"planner"},
    "void_check": {"planner"},
    "record_main_merged": {"system"},
    "record_conflict": {"system"},
    # Direction 2 (design 5.7, 5.10)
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


def settle(store, rid: str, reading: str = "Build what the requirement says.", scanned: bool = True) -> None:
    """The planner says the direction is settled, and the reviewer's scan of the code that follows is in, so that a
    plan can be made (design 5.13, 5.14). `scanned=False` stops before the scan (tests/test_v012_scan.py)."""
    store.act(ACTOR["planner"], "planner", "reply", requirement_id=rid, kind="settled", reading=reading)
    if scanned:
        scan(store, rid)


def scan(store, rid: str, **report) -> dict:
    """The system begins the scan for the planner's latest reading, and the reviewer hands in its report."""
    store.act(ACTOR["system"], "system", "begin_scan", requirement_id=rid)
    return store.act(ACTOR["reviewer"], "reviewer", "report_scan", requirement_id=rid,
                     **{"asked": "P1: what the requirement says", "code": "pager.py: nothing there yet", **report})


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-rules-")
        self.path = os.path.join(self.tmp, "onto.db")
        self.s = Store(self.path)

    def tearDown(self):
        self.s.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reopen(self) -> None:
        self.s.close()
        self.s = Store(self.path)

    # --- acting ---------------------------------------------------------------------------------

    def do(self, role: str, action: str, /, **args) -> dict:
        return self.s.act(ACTOR[role], role, action, **args)

    def last_event(self) -> dict:
        return self.s.events()[-1]

    def assert_refusal_logged(self, role: str, action: str, message: str, session: int | None = None) -> dict:
        event = self.last_event()
        self.assertEqual((event["action"], event["role"], event["ok"]), (action, role, 0))
        if session is not None:
            self.assertEqual(event["session"], session)
        refused = json.loads(event["detail"])["refused"]
        if message.startswith("bad arguments"):
            self.assertTrue(refused.startswith("bad arguments"))
        else:
            self.assertEqual(refused, message)
        return event

    def refused(self, role: str, action: str, /, **args) -> str:
        """Assert the action is refused, and that the refusal is in the events table."""
        before = len(self.s.events())
        with self.assertRaises(RuleError) as caught:
            self.do(role, action, **args)
        message = str(caught.exception)
        self.assertEqual(len(self.s.events()), before + 1, "exactly one event per attempt")
        self.assert_refusal_logged(role, action, message)
        return message

    def refused_session(self, token: str, action: str, /, **args) -> str:
        with self.assertRaises(RuleError) as caught:
            self.s.act_session(token, action, **args)
        self.assertEqual(self.last_event()["ok"], 0)
        self.assertEqual(self.last_event()["action"], action)
        return str(caught.exception)

    # --- building state -------------------------------------------------------------------------

    def submit(self, text: str = REQ, settled: bool = True) -> str:
        """A requirement the planner can plan: the conversation before the plan (design 5.13) is over, with
        nothing asked. `settled=False` leaves it as the person submitted it (tests/test_v012_talk.py)."""
        rid = self.do("human", "submit_requirement", text=text)["requirement_id"]
        if settled:
            settle(self.s, rid)
        return rid

    def plan(self, rid: str, files=None, checks=None) -> str:
        return self.do("planner", "create_task", requirement_id=rid, title="paginate",
                       spec="Write paginate() in pager.py with tests.", files=list(files or FILES),
                       checks=list(checks or CHECKS))["task_id"]

    def approved(self, said: str = "") -> tuple[str, str]:
        """`said`: a turn of the person's in the conversation before the plan (design 5.13). It is their own
        words, as the requirement text is, so the planner may quote it later."""
        rid = self.submit()
        if said:
            self.do("human", "say", requirement_id=rid, text=said)
            self.do("planner", "get_requirement", requirement_id=rid)
            settle(self.s, rid)
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        return rid, tid

    def submit_and_record(self, tid: str, sha: str = "abc123") -> None:
        self.do("implementer", "submit_change", task_id=tid, summary="paginate with validation")
        self.do("system", "record_change", task_id=tid, sha=sha, author="dsh")

    def in_review(self, **approve) -> tuple[str, str]:
        rid, tid = self.approved(**approve)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        return rid, tid

    def check_ids(self, tid: str) -> list[str]:
        return [c["id"] for c in self.s.checks(tid)]

    def report(self, tid: str, check: str | None = None, file: str = "pager.py", summary="page 0 returns []") -> str:
        check = check or self.check_ids(tid)[-1]
        return self.do("reviewer", "report_defect", task_id=tid, check_id=check, file=file,
                       summary=summary)["defect_id"]

    def open_defects(self, tid: str) -> list[str]:
        return [d["id"] for d in self.s.defects(tid) if d["status"] == "open"]

    def to_rework(self, **approve) -> tuple[str, str, str]:
        rid, tid = self.in_review(**approve)
        did = self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        return rid, tid, did

    def note(self, tid: str, role: str, kind: str = "ruling", text: str = "a note", defect_id: str = "") -> str:
        return self.do(role, "leave_note", task_id=tid, kind=kind, text=text, defect_id=defect_id)["note_id"]

    def hold(self, tid: str) -> dict:
        """What the scheduler does once a session that left a note is over, with nothing submitted."""
        return self.do("system", "hold_for_notes", task_id=tid)

    def rule(self, tid: str, verdict: str, reason: str = "ruled", quote: str = "") -> dict:
        """The planner rules, the same way, on every note of the task that waits for it. The last result."""
        if self.s.task(tid)["status"] != "noted":
            self.hold(tid)
        result = {}
        for m in self.s.blocking_notes(tid):
            result = self.do("planner", "rule_note", task_id=tid, note_id=m["id"], verdict=verdict, reason=reason,
                             quote=quote)
        return result

    def disputed(self, **approve) -> tuple[str, str, str]:
        """An implementer's note that a defect is wrong. The task is still in rework: its session is not over."""
        rid, tid, did = self.to_rework(**approve)
        self.note(tid, "implementer", text="this is out of scope", defect_id=did)
        return rid, tid, did

    def fix_all(self, tid: str) -> None:
        for did in self.open_defects(tid):
            self.do("implementer", "mark_fixed", task_id=tid, defect_id=did, note="added the check")

    def review_round(self, tid: str) -> dict:
        """From in_review: verify every fix as passed, file one new defect, request changes."""
        for d in self.s.defects(tid):
            if d["status"] == "fixed":
                self.do("reviewer", "verify_fix", task_id=tid, defect_id=d["id"], passed=True, note="ok")
        self.report(tid, summary=f"another edge case, round {self.s.task(tid)['round'] + 1}")
        return self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")

    def rounds(self, tid: str, n: int) -> dict:
        """From in_review, run `n` request_changes, resubmitting between them. Returns the last result."""
        result = {}
        for i in range(n):
            if i:
                self.fix_all(tid)
                self.submit_and_record(tid, sha=f"sha{i}")
            result = self.review_round(tid)
        return result

    def ruling_pending(self) -> tuple[str, str]:
        """A task whose 5th request_changes exceeded the round limit of 4: it waits for the planner's ruling."""
        rid, tid = self.in_review()
        self.rounds(tid, ROUND_LIMIT + 1)
        return rid, tid

    def merged(self) -> tuple[str, str]:
        rid, tid = self.in_review()
        self.do("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.do("system", "merge", task_id=tid)
        return rid, tid

    def decision(self, rid: str) -> dict:
        d = self.s.open_decision(rid)
        self.assertIsNotNone(d, "a decision should be open")
        return d

    def effects(self, decision_id: str) -> list[str]:
        row = next(d for d in self.s.decisions() if d["id"] == decision_id)
        return json.loads(row["effects"])

    def answer(self, decision_id: str, choice: int, **extra) -> dict:
        return self.do("human", "answer_decision", decision_id=decision_id, choice=choice, **extra)

    def choose(self, rid: str, effect: str, **extra) -> dict:
        d = self.decision(rid)
        return self.answer(d["id"], [e.partition(":")[0] for e in self.effects(d["id"])].index(effect), **extra)

    def session(self, rid: str, role: str, purpose: str, tid: str | None = None) -> str:
        return self.do("system", "begin_session", requirement_id=rid, task_id=tid, agent=ACTOR[role], role=role,
                       purpose=purpose)["token"]


# ====================================================================================================
# 5.7 the role/action matrix
# ====================================================================================================


class RoleMatrix(StoreCase):
    def test_matrix_matches_the_design(self):
        from freehands.store import ALLOWED
        self.assertEqual({a: set(r) for a, r in ALLOWED.items()}, DESIGN_MATRIX)

    def test_every_role_is_refused_every_action_it_may_not_take_and_the_refusal_is_logged(self):
        cells = 0
        for action, allowed in DESIGN_MATRIX.items():
            for role in ROLES:
                if role in allowed:
                    continue
                with self.subTest(action=action, role=role):
                    message = self.refused(role, action)
                    self.assertEqual(message, f"role `{role}` may not {action}")
                    cells += 1
        self.assertEqual(cells, len(DESIGN_MATRIX) * len(ROLES) - sum(map(len, DESIGN_MATRIX.values())))
        refusals = [e for e in self.s.events() if not e["ok"]]
        self.assertEqual(len(refusals), cells)
        self.assertEqual(self.s.requirements(), [], "no refused action changed anything")

    def test_every_allowed_cell_passes_the_role_check(self):
        for action, allowed in DESIGN_MATRIX.items():
            for role in sorted(allowed):
                with self.subTest(action=action, role=role):
                    try:
                        self.do(role, action)  # no arguments: refused later, but never for the role
                    except RuleError as refusal:
                        self.assertNotIn("may not", str(refusal))

    def test_unknown_action_is_refused_for_every_role(self):
        for role in ROLES:
            self.assertEqual(self.refused(role, "drop_table"), f"role `{role}` may not drop_table")

    def test_reviewer_cannot_submit_or_merge_on_a_real_task(self):
        rid, tid = self.in_review()
        self.assertIn("may not", self.refused("reviewer", "submit_change", task_id=tid, summary="x"))
        self.assertIn("may not", self.refused("reviewer", "merge", task_id=tid))
        self.assertIn("may not", self.refused("implementer", "report_defect", task_id=tid, check_id="C-1",
                                              file="pager.py", summary="x"))
        self.assertIn("may not", self.refused("implementer", "finish_review", task_id=tid, verdict="approve"))
        self.assertIn("may not", self.refused("planner", "finish_review", task_id=tid, verdict="approve"))
        self.assertIn("may not", self.refused("human", "finish_review", task_id=tid, verdict="approve"))
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_session_role_comes_from_the_token_and_refusals_carry_the_session(self):
        rid, tid = self.in_review()
        token = self.session(rid, "implementer", "implement", tid)
        n = self.s.sessions(rid)[-1]["n"]
        with self.assertRaises(RuleError) as caught:
            self.s.act_session(token, "finish_review", verdict="approve")
        self.assertEqual(str(caught.exception), "role `implementer` may not finish_review")
        self.assert_refusal_logged("implementer", "finish_review", str(caught.exception), session=n)
        self.assertEqual(self.last_event()["actor"], "dsh")
        with self.assertRaises(RuleError):
            self.s.act_session(token, "approve_plan")
        self.assert_refusal_logged("implementer", "approve_plan", "role `implementer` may not approve_plan", session=n)

    def test_human_cannot_read_tasks(self):
        rid, tid = self.approved()
        self.assertEqual(self.refused("human", "get_task", task_id=tid), "role `human` may not get_task")


# ====================================================================================================
# Requirement lifecycle and create_task (5.5, 5.6 rows 创建任务)
# ====================================================================================================


class Requirements(StoreCase):
    def test_submit_stores_text_exactly_as_typed_in_draft(self):
        text = "  第一行\n\n  paginate(items, page, size)  \t\n"
        rid = self.submit(text)
        self.assertEqual(rid, "R-1")
        req = self.s.requirement(rid)
        self.assertEqual((req["text"], req["status"]), (text, "draft"))
        self.assertEqual(self.submit(), "R-2")

    def test_submit_refuses_blank_text(self):
        self.assertIn("needs some text", self.refused("human", "submit_requirement", text="  \n "))
        self.assertEqual(self.s.requirements(), [])

    def test_create_task_moves_requirement_to_awaiting_approval_with_planner_checks(self):
        rid = self.submit()
        tid = self.plan(rid)
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["round"], task["round_limit"]), ("todo", 0, ROUND_LIMIT))
        self.assertEqual([(c["text"], c["source"]) for c in self.s.checks(tid)], [(c, "planner") for c in CHECKS])

    def test_create_task_needs_two_checks(self):
        rid = self.submit()
        self.assertIn("at least two", self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                                   files=["a.py"], checks=["only one"]))
        self.assertIn("at least two", self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                                   files=["a.py"], checks=["one", "   ", ""]))
        self.assertEqual(self.s.requirement(rid)["status"], "draft")

    def test_create_task_needs_files(self):
        rid = self.submit()
        self.assertIn("files", self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                            files=[], checks=CHECKS))

    def test_create_task_needs_title_and_spec(self):
        rid = self.submit()
        self.assertIn("title and a spec", self.refused("planner", "create_task", requirement_id=rid, title=" ",
                                                       spec="s", files=["a.py"], checks=CHECKS))
        self.assertIn("title and a spec", self.refused("planner", "create_task", requirement_id=rid, title="t",
                                                       spec="", files=["a.py"], checks=CHECKS))

    def test_create_task_cleans_paths(self):
        rid = self.submit()
        tid = self.plan(rid, files=["./pager.py", "  src/lib/  ", "docs/a b.md"])
        self.assertEqual(json.loads(self.s.task(tid)["files"]), ["pager.py", "src/lib/", "docs/a b.md"])

    def test_create_task_refuses_paths_outside_the_repository(self):
        rid = self.submit()
        for bad in ["/etc/passwd", "../outside.py", "src/../../x.py", "a/../b.py", "", "   ", "./"]:
            with self.subTest(path=bad):
                self.assertIn("not a path inside the repository",
                              self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                           files=["ok.py", bad], checks=CHECKS))
        self.assertEqual(self.s.requirement(rid)["status"], "draft")

    def test_create_task_refuses_a_file_listed_twice_after_cleaning(self):
        rid = self.submit()
        self.assertIn("listed twice", self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                                   files=["pager.py", "./pager.py"], checks=CHECKS))

    def test_create_task_only_while_draft(self):
        rid = self.submit()
        self.plan(rid)
        msg = self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s", files=["a.py"],
                           checks=CHECKS)
        self.assertIn("`awaiting_approval`", msg)
        self.assertIn("only while it is `draft`", msg)
        self.do("human", "approve_plan", requirement_id=rid)
        self.assertIn("`approved`", self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                                 files=["a.py"], checks=CHECKS))

    def test_one_active_task_per_requirement(self):
        rid = self.submit()
        self.plan(rid)
        # No action leads back to `draft` while a task is live; force it to reach the guard.
        self.s.db.execute("UPDATE requirements SET status = 'draft' WHERE id = ?", (rid,))
        self.assertIn("exactly one task per requirement",
                      self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s", files=["a.py"],
                                   checks=CHECKS))
        self.assertEqual(len(self.s._all("SELECT * FROM tasks")), 1)

    def test_another_requirement_gets_its_own_task(self):
        r1, r2 = self.submit(), self.submit("另一个需求：写一个 slugify 函数")
        t1, t2 = self.plan(r1), self.plan(r2)
        self.assertEqual((self.s.task(t1)["requirement_id"], self.s.task(t2)["requirement_id"]), (r1, r2))

    def test_planner_session_is_bound_to_its_requirement(self):
        r1, r2 = self.submit(), self.submit("另一个需求")
        token = self.session(r1, "planner", "plan")
        msg = self.refused_session(token, "create_task", requirement_id=r2, title="t", spec="s", files=["a.py"],
                                   checks=CHECKS)
        self.assertIn("fixed by your session", msg)
        tid = self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)["task_id"]
        self.assertEqual(self.s.task(tid)["requirement_id"], r1)
        self.assertEqual(self.s.requirement(r2)["status"], "draft")


# ====================================================================================================
# approve_plan and replan (5.5, C6)
# ====================================================================================================


class Approval(StoreCase):
    def setUp(self):
        super().setUp()
        self.rid = self.submit()
        self.tid = self.plan(self.rid)
        self.c1, self.c2 = self.check_ids(self.tid)

    def test_approve_moves_requirement_to_approved(self):
        result = self.do("human", "approve_plan", requirement_id=self.rid)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(self.s.requirement(self.rid)["status"], "approved")

    def test_approve_only_while_awaiting_approval(self):
        self.do("human", "approve_plan", requirement_id=self.rid)
        self.assertIn("only a plan awaiting approval", self.refused("human", "approve_plan", requirement_id=self.rid))
        draft = self.submit()
        self.assertIn("`draft`", self.refused("human", "approve_plan", requirement_id=draft))

    # v0.12, stage 3 (design 5.13): nothing is added, dropped or edited at approval, and there is no `replan`.
    # A person who wants something else says so, as a turn of the conversation: stored as typed, the plan
    # shown is voided, and the planner plans again with their words.

    def test_approve_takes_no_extras_and_a_refused_one_changes_nothing(self):
        typed = "  负数 page 要抛 ValueError，并在消息里写明 page 的值  "
        for extra in ({"add": [typed]}, {"edit": {self.c2: "page < 1 raises ValueError('page')"}},
                      {"drop": [self.c1]}, {"drop": [self.c1, self.c2], "add": ["first", "second"]},
                      {"add_to": {self.tid: [typed]}}, {"add": ["  "]}):
            with self.subTest(extra=extra):
                msg = self.refused("human", "approve_plan", requirement_id=self.rid, **extra)
                self.assertTrue(msg.startswith("bad arguments for approve_plan"), msg)
        checks = self.s.checks(self.tid, active_only=False)
        self.assertEqual([(c["status"], c["source"], c["text"]) for c in checks],
                         [("active", "planner", CHECKS[0]), ("active", "planner", CHECKS[1])])
        self.assertEqual(self.s.requirement(self.rid)["status"], "awaiting_approval")

    def test_what_the_person_adds_is_a_turn_stored_as_typed(self):
        typed = "  负数 page 要抛 ValueError，并在消息里写明 page 的值  "
        self.do("human", "say", requirement_id=self.rid, text=typed)
        (turn,) = self.s.turns(self.rid)
        self.assertEqual((turn["who"], turn["kind"], turn["text"]), ("person", "say", typed))
        self.assertEqual(self.s.notes(self.rid), [])  # a turn of the conversation, not a note on the side

    def test_a_check_from_their_words_is_theirs_in_the_new_plan(self):
        self.do("human", "say", requirement_id=self.rid, text="size 为 0 时也要抛 ValueError")
        self.do("planner", "get_requirement", requirement_id=self.rid)
        settle(self.s, self.rid)
        made = self.do("planner", "create_plan", requirement_id=self.rid, summary="s", tasks=[{
            "name": "a", "title": "paginate", "spec": "s", "checks": CHECKS,
            "checks_from_person": [{"text": "size 为 0 时抛 ValueError。", "quote": "size 为 0 时也要抛 ValueError"}],
            "depends_on": [], "review_first": False}])
        theirs = self.s.checks(made["parts"]["a"])[-1]
        self.assertEqual((theirs["text"], theirs["from_person"], theirs["quote"]),
                         ("size 为 0 时抛 ValueError。", 1, "size 为 0 时也要抛 ValueError"))
        self.do("human", "approve_plan", requirement_id=self.rid)
        self.assertIn("comes from the person's own words", self.refused(
            "planner", "set_check", requirement_id=self.rid, op="drop", check_id=theirs["id"], reason="r"))

    def test_dropped_check_is_kept_but_inactive_and_cannot_be_cited(self):
        # Since v0.12 it is the planner that drops a check it wrote (set_check), once the plan is approved.
        self.do("human", "approve_plan", requirement_id=self.rid)
        self.do("planner", "set_check", requirement_id=self.rid, op="add", part=self.tid,
                text="size < 1 raises ValueError", reason="r")
        self.do("planner", "set_check", requirement_id=self.rid, op="drop", check_id=self.c1, reason="r")
        statuses = {c["id"]: c["status"] for c in self.s.checks(self.tid, active_only=False)}
        self.assertEqual(statuses[self.c1], "dropped")
        self.assertEqual(len(self.s.checks(self.tid)), 2)
        self.do("system", "start_work", task_id=self.tid)
        self.submit_and_record(self.tid)
        self.assertIn("not an acceptance check", self.refused("reviewer", "report_defect", task_id=self.tid,
                                                              check_id=self.c1, file="pager.py", summary="x"))

    def test_a_plan_keeps_at_least_two_active_checks(self):
        self.do("human", "approve_plan", requirement_id=self.rid)
        msg = self.refused("planner", "set_check", requirement_id=self.rid, op="drop", check_id=self.c1, reason="r")
        self.assertIn("at least two", msg)
        self.assertEqual([c["status"] for c in self.s.checks(self.tid, active_only=False)], ["active", "active"])

    def test_saying_so_stores_the_words_verbatim_and_voids_tasks_without_deleting(self):
        note = "  检查项没覆盖 size < 1。\n另外 tests/ 目录不要动。 "
        result = self.do("human", "say", requirement_id=self.rid, text=note)
        self.assertEqual(result["voided"], [self.tid])
        self.assertEqual(self.s.requirement(self.rid)["status"], "draft")
        self.assertEqual(self.s.task(self.tid)["status"], "void")
        self.assertEqual(len(self.s.checks(self.tid, active_only=False)), 2, "voided task keeps its checks")
        (stored,) = self.s.turns(self.rid)
        self.assertEqual((stored["who"], stored["text"]), ("person", note))

    def test_a_turn_needs_words(self):
        self.assertIn("say something", self.refused("human", "say", requirement_id=self.rid, text="  "))
        self.assertEqual(self.s.task(self.tid)["status"], "todo")

    def test_the_plan_is_set_aside_only_before_it_is_approved(self):
        self.do("human", "approve_plan", requirement_id=self.rid)
        self.assertIn("is approved and the work is under way",
                      self.refused("human", "say", requirement_id=self.rid, text="redo"))
        self.assertEqual(self.s.task(self.tid)["status"], "todo")
        self.assertIn("may not replan", self.refused("human", "replan", requirement_id=self.rid, note="redo"))

    def test_after_the_person_objects_a_new_task_can_be_created_and_planner_sees_history(self):
        note = "检查项没覆盖 size < 1"
        self.do("human", "say", requirement_id=self.rid, text=note)
        token = self.session(self.rid, "planner", "plan")
        seen = self.s.act_session(token, "get_requirement")
        self.assertEqual(seen["requirement"]["text"], REQ)
        self.assertEqual([(t["who"], t["text"]) for t in seen["conversation"]["turns"]], [("person", note)])
        (old,) = seen["plans"]
        self.assertEqual((old["task_id"], old["status"]), (self.tid, "void"))
        self.assertEqual([c["text"] for c in old["checks"]], CHECKS)
        # The report the reviewer made for the first reading still covers this: the planner keeps it (design 5.14).
        kept = self.s.act_session(token, "reply", kind="settled", reading="paginate, and size < 1 is an error",
                                  rescan=False)
        self.assertEqual(kept["scan"], "kept")
        new = self.s.act_session(token, "create_task", title="t2", spec="s", files=["pager.py"],
                                 checks=CHECKS + ["size < 1 raises ValueError"])["task_id"]
        self.assertNotEqual(new, self.tid)
        self.assertEqual(self.s.current_task(self.rid)["id"], new)
        seen = self.s.act_session(token, "get_requirement")
        self.assertEqual([(p["task_id"], p["status"]) for p in seen["plans"]], [(self.tid, "void"), (new, "todo")])

    def test_get_requirement_is_logged_without_its_result(self):
        token = self.session(self.rid, "planner", "plan")
        self.s.act_session(token, "get_requirement")
        event = self.last_event()
        self.assertEqual((event["action"], event["ok"], json.loads(event["detail"])["result"]),
                         ("get_requirement", 1, "…"))


# ====================================================================================================
# Work, review, rework (5.6 rows 开工, 声明完成, 登记缺陷, 标记已修复, 复验, 结束验收, 合并)
# ====================================================================================================


class Work(StoreCase):
    def test_start_work_refused_before_approval(self):
        rid = self.submit()
        tid = self.plan(rid)
        msg = self.refused("system", "start_work", task_id=tid)
        self.assertIn("only after a person approves the plan", msg)
        self.assertEqual(self.s.task(tid)["status"], "todo")

    def test_start_work_only_from_todo(self):
        rid, tid = self.approved()
        self.assertEqual(self.do("system", "start_work", task_id=tid)["status"], "in_progress")
        self.assertIn("`in_progress`", self.refused("system", "start_work", task_id=tid))

    def test_start_work_refused_on_a_voided_task(self):
        rid = self.submit()
        tid = self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="redo it")
        self.assertIn("`void`", self.refused("system", "start_work", task_id=tid))

    def test_submit_change_only_in_progress_or_rework(self):
        rid, tid = self.approved()
        self.assertIn("`todo`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        self.assertIn("`in_review`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))

    def test_submit_change_needs_a_summary(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        self.assertIn("one sentence", self.refused("implementer", "submit_change", task_id=tid, summary="  "))
        self.assertIsNone(self.s.task(tid)["pending_submission"])

    def test_submit_marks_pending_and_record_change_sends_to_review(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        self.do("implementer", "submit_change", task_id=tid, summary="first version")
        task = self.s.task(tid)
        self.assertEqual(task["status"], "in_progress")
        self.assertTrue(task["pending_submission"].startswith(f"{tid}.0."))
        result = self.do("system", "record_change", task_id=tid, sha="abc", author="dsh")
        self.assertEqual(result["status"], "in_review")
        change = self.s.latest_change(tid)
        self.assertEqual((change["sha"], change["round"], change["summary"], change["submission"]),
                         ("abc", 0, "first version", task["pending_submission"]))
        self.assertIsNone(self.s.task(tid)["pending_submission"])

    def test_record_change_refused_without_a_submission(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        self.assertIn("has not called submit_change",
                      self.refused("system", "record_change", task_id=tid, sha="abc", author="dsh"))

    def test_report_defect_only_in_review(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        self.assertIn("`in_progress`", self.refused("reviewer", "report_defect", task_id=tid, check_id="C-1",
                                                    file="pager.py", summary="x"))

    def test_report_defect_must_cite_a_check_of_this_task_and_suggests_a_note_to_the_planner(self):
        rid, tid = self.in_review()
        other = self.submit("另一个需求")
        foreign = self.check_ids(self.plan(other))[0]
        for check in ["C-99", foreign]:
            msg = self.refused("reviewer", "report_defect", task_id=tid, check_id=check, file="pager.py", summary="x")
            self.assertIn("not an acceptance check", msg)
            self.assertIn("leave_note", msg)  # D7: the planner can add a check; before, only the person could be asked
            self.assertNotIn("escalate", msg)

    def test_report_defect_takes_a_file_the_task_did_not_list_but_must_name_one(self):
        # v0.12, stage 0 (design 5.2): the task's files are a hint. Until then a defect outside them was refused
        # and the reviewer could only ask the person.
        rid, tid = self.in_review()
        for file in ("other.py", "tests"):
            self.report(tid, file=file)
        self.assertEqual([d["file"] for d in self.s.defects(tid)], ["other.py", "tests"])
        self.assertIn("name the file", self.refused(
            "reviewer", "report_defect", task_id=tid, check_id="C-1", file="  ", summary="x"))

    def test_report_defect_accepts_owned_files_and_directory_contents(self):
        rid, tid = self.in_review()
        for path in ["pager.py", "./pager.py", "tests/test_pager.py", "tests/unit/test_x.py"]:
            with self.subTest(path=path):
                self.report(tid, file=path)
        self.assertEqual(len(self.s.defects(tid)), 4)
        self.assertEqual(self.s.defects(tid)[0]["change_id"], self.s.latest_change(tid)["id"])

    def test_a_changed_path_that_escapes_a_listed_directory_counts_as_outside_the_plan(self):
        # 5.2: `tests/../secret.py` is `secret.py`, not something under `tests/`. The list no longer decides what
        # a defect may name or what is committed (v0.12); it decides what a change lists as `unplanned`.
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        self.do("implementer", "submit_change", task_id=tid, summary="s")
        made = self.do("system", "record_change", task_id=tid, sha="abc", author="dsh",
                       changed=["pager.py", "tests/test_pager.py", "tests/../secret.py", "other.py", "other.py"])
        self.assertEqual(made["unplanned"], ["tests/../secret.py", "other.py"])
        self.assertEqual(self.do("reviewer", "get_task", task_id=tid)["latest_change"]["unplanned_paths"],
                         ["tests/../secret.py", "other.py"])

    def test_report_defect_needs_a_summary(self):
        rid, tid = self.in_review()
        self.assertIn("how to reproduce", self.refused("reviewer", "report_defect", task_id=tid, check_id="C-1",
                                                       file="pager.py", summary=" "))

    def test_mark_fixed_only_in_rework_on_an_open_defect(self):
        rid, tid = self.in_review()
        did = self.report(tid)
        self.assertIn("`in_review`", self.refused("implementer", "mark_fixed", task_id=tid, defect_id=did, note="x"))
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.assertIn("say what you changed", self.refused("implementer", "mark_fixed", task_id=tid, defect_id=did,
                                                           note=" "))
        self.do("implementer", "mark_fixed", task_id=tid, defect_id=did, note="added the check")
        msg = self.refused("implementer", "mark_fixed", task_id=tid, defect_id=did, note="again")
        self.assertIn("`fixed`", msg)
        self.assertIn("no defect D-99", self.refused("implementer", "mark_fixed", task_id=tid, defect_id="D-99",
                                                     note="x"))

    def test_submit_change_refused_while_a_defect_is_open_and_lists_them(self):
        rid, tid, did = self.to_rework()
        msg = self.refused("implementer", "submit_change", task_id=tid, summary="again")
        self.assertIn("defects still open", msg)
        self.assertIn(did, msg)

    def test_verify_fix_only_in_review_and_on_a_fixed_defect(self):
        rid, tid, did = self.to_rework()
        self.assertIn("`rework`", self.refused("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=True,
                                               note="x"))
        self.fix_all(tid)
        self.submit_and_record(tid, "def")
        other = self.report(tid)
        self.assertIn("only a defect marked `fixed`", self.refused("reviewer", "verify_fix", task_id=tid,
                                                                   defect_id=other, passed=True, note="x"))
        self.assertIn("true or false", self.refused("reviewer", "verify_fix", task_id=tid, defect_id=did,
                                                    passed="yes", note="x"))
        self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=True, note="ok")
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["closed_by"]), ("closed", "reviewer"))

    def test_failed_verification_reopens_and_counts(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.submit_and_record(tid, "def")
        result = self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=False, note="still []")
        self.assertEqual((result["status"], result["failed_fixes"]), ("open", 1))
        self.assertEqual(self.s.task(tid)["status"], "in_review")
        self.assertIsNone(self.s.open_decision(rid))

    def test_finish_review_approve_refused_with_unverified_fix(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.submit_and_record(tid, "def")
        msg = self.refused("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.assertIn("verify these fixes first", msg)
        self.assertIn(did, msg)

    def test_finish_review_approve_refused_with_open_defect(self):
        rid, tid = self.in_review()
        did = self.report(tid)
        msg = self.refused("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.assertIn("cannot approve", msg)
        self.assertIn(did, msg)
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_request_changes_needs_an_open_defect(self):
        rid, tid = self.in_review()
        self.assertIn("report it with report_defect",
                      self.refused("reviewer", "finish_review", task_id=tid, verdict="request_changes"))

    def test_finish_review_refuses_unknown_verdict(self):
        rid, tid = self.in_review()
        self.assertIn("verdict must be", self.refused("reviewer", "finish_review", task_id=tid, verdict="lgtm"))

    def test_request_changes_moves_to_rework_and_counts_a_round(self):
        rid, tid, did = self.to_rework()
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["round"], task["ruling"]), ("rework", 1, 0))

    def test_rework_loop_to_merge(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.submit_and_record(tid, "def")
        self.assertEqual(self.s.latest_change(tid)["round"], 1)
        self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=True, note="ok")
        self.assertEqual(self.do("reviewer", "finish_review", task_id=tid, verdict="approve")["status"], "accepted")
        self.assertEqual(self.do("system", "merge", task_id=tid)["status"], "merged")

    def test_merge_only_when_accepted(self):
        rid, tid = self.in_review()
        msg = self.refused("system", "merge", task_id=tid)
        self.assertIn("only an accepted task", msg)
        self.assertIn("`in_review`", msg)

    def test_finish_review_refused_outside_review(self):
        rid, tid, did = self.to_rework()
        self.assertIn("`rework`", self.refused("reviewer", "finish_review", task_id=tid, verdict="approve"))

    def test_action_without_a_task_is_refused(self):
        rid = self.submit()
        token = self.session(rid, "planner", "plan")
        self.assertIn("none is bound", self.refused_session(token, "get_task"))


# ====================================================================================================
# Disputes (5.4, C1)
# ====================================================================================================


class Disputes(StoreCase):
    """A defect the implementer thinks wrong: a note to the planner about it (v0.12; before, `dispute_defect`)."""

    def test_a_note_about_a_defect_marks_it_disputed_with_the_reason(self):
        rid, tid, did = self.disputed()
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["disputed"], defect["dispute_reason"]),
                         ("disputed", 1, "this is out of scope"))
        (note,) = self.s.blocking_notes(tid)
        self.assertEqual((note["author"], note["kind"], note["topic"], note["defect_id"]),
                         ("implementer", "ruling", "defect", did))

    def test_the_note_needs_text(self):
        rid, tid, did = self.to_rework()
        self.assertIn("write the note", self.refused("implementer", "leave_note", task_id=tid, kind="ruling", text=" ",
                                                     defect_id=did))

    def test_a_note_about_a_defect_only_in_rework(self):
        rid, tid = self.in_review()
        did = self.report(tid)
        self.assertIn("`in_review`", self.refused("implementer", "leave_note", task_id=tid, kind="ruling", text="x",
                                                  defect_id=did))

    def test_a_note_only_about_an_open_defect(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.assertIn("about an open defect", self.refused("implementer", "leave_note", task_id=tid, kind="ruling",
                                                           text="x", defect_id=did))

    def test_a_note_about_a_defect_asks_for_a_ruling_and_only_the_implementer_leaves_one(self):
        rid, tid, did = self.to_rework()
        self.assertIn("asks for a ruling", self.refused("implementer", "leave_note", task_id=tid, kind="info",
                                                        text="x", defect_id=did))
        rid2, tid2 = self.in_review()
        d2 = self.report(tid2)
        self.assertIn("only the implementer", self.refused("reviewer", "leave_note", task_id=tid2, kind="ruling",
                                                           text="x", defect_id=d2))

    def test_no_limit_per_defect_the_planner_stops_the_back_and_forth(self):
        # D9: a defect could be disputed once. Now as often as the implementer has reason to; what stops the two
        # going back and forth is the count of refusals (see NotesToThePlanner in tests/test_v012_notes.py).
        rid, tid, did = self.disputed()
        self.rule(tid, verdict="refuse", reason="in scope", quote="参数不合法时要报错")
        self.assertEqual(self.s.defects(tid)[0]["status"], "open")
        self.note(tid, "implementer", text="still out of scope", defect_id=did)
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["disputed"], defect["dispute_reason"]),
                         ("disputed", 2, "still out of scope"))

    def test_c1_submit_change_refused_while_a_defect_has_a_note(self):
        rid, tid, did = self.disputed()
        msg = self.refused("implementer", "submit_change", task_id=tid, summary="done")
        self.assertIn("left a note about", msg)
        self.assertIn(did, msg)
        self.assertIsNone(self.s.task(tid)["pending_submission"])

    def test_submit_refusal_says_how_to_object_to_a_defect(self):
        rid, tid, did = self.to_rework()
        msg = self.refused("implementer", "submit_change", task_id=tid, summary="done")
        self.assertIn(did, msg)
        self.assertIn("leave_note with its `defect_id`", msg)

    def test_dismiss_defect_on_a_disputed_defect_points_to_its_note(self):
        rid, tid, did = self.disputed()
        self.hold(tid)
        self.assertEqual(self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did, reason="r",
                                      quote="页码从 1 开始"),
                         f"the implementer left a note about {did}; rule on that note with rule_note")
        self.assertEqual(self.s.defects(tid)[-1]["status"], "disputed")

    def test_c1_note_everything_then_submit_is_refused(self):
        rid, tid = self.in_review()
        d1, d2 = self.report(tid), self.report(tid, check="C-1")
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        for did in (d1, d2):
            self.note(tid, "implementer", text="out of scope", defect_id=did)
        msg = self.refused("implementer", "submit_change", task_id=tid, summary="done")
        self.assertIn(d1, msg)
        self.assertIn(d2, msg)

    def test_c1_finish_review_approve_refused_while_a_defect_is_disputed(self):
        # No action sequence brings a disputed defect into review (see the next test), so the state
        # is forced to reach the guard the design asks for in C1.
        rid, tid = self.in_review()
        d1, d2 = self.report(tid), self.report(tid, check="C-1")
        self.s.db.execute("UPDATE defects SET status = 'closed' WHERE id = ?", (d1,))
        self.s.db.execute("UPDATE defects SET status = 'disputed', disputed = 1 WHERE id = ?", (d2,))
        msg = self.refused("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.assertIn("open or disputed", msg)
        self.assertIn(d2, msg)
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_c1_a_note_about_a_defect_cannot_follow_a_submission(self):
        # Every defect is fixed or closed once submit_change succeeds, so nothing is left to object to before
        # the change is recorded: an unruled note about a defect never reaches review.
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="fixed")
        self.assertIn("about an open defect", self.refused("implementer", "leave_note", task_id=tid, kind="ruling",
                                                           text="out of scope", defect_id=did))
        made = self.do("system", "record_change", task_id=tid, sha="def", author="dsh")
        self.assertEqual(made["status"], "in_review")
        self.assertEqual(self.s.blocking_notes(tid), [])

    def test_the_task_stops_for_the_planner_once_the_session_is_over(self):
        rid, tid, did = self.disputed()
        self.assertEqual(self.s.task(tid)["status"], "rework", "the implementer may still fix the other defects")
        held = self.hold(tid)
        task = self.s.task(tid)
        self.assertEqual((held["status"], task["status"], task["resume_status"]), ("noted", "noted", "rework"))

    def test_refusing_the_note_reopens_the_defect_with_the_ruling(self):
        rid, tid, did = self.disputed()
        result = self.rule(tid, verdict="refuse", reason="the requirement asks for an error", quote="参数不合法时要报错")
        self.assertEqual(result["task_status"], "rework")
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["ruling_note"]), ("open", "the requirement asks for an error"))
        self.assertEqual(self.s.memos(rid)[0]["quote"], "参数不合法时要报错")
        self.assertIn("still open", self.refused("implementer", "submit_change", task_id=tid, summary="x"))

    def test_letting_the_note_through_closes_the_defect_by_planner_and_unblocks_submit(self):
        rid, tid, did = self.disputed()
        result = self.rule(tid, verdict="let_through", reason="out of scope", quote="页码从 1 开始")
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["closed_by"], defect["ruling_quote"]),
                         ("closed", "planner", "页码从 1 开始"))
        # Nothing is left to fix, so the same change is reviewed again, by a reviewer: no wasted implementer session.
        self.assertEqual((result["task_status"], self.s.task(tid)["status"]), ("in_review", "in_review"))

    def test_with_another_defect_to_fix_the_task_goes_back_to_the_implementer(self):
        rid, tid = self.in_review()
        d1, d2 = self.report(tid), self.report(tid, check="C-1")
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.note(tid, "implementer", text="out of scope", defect_id=d1)
        self.assertEqual(self.rule(tid, verdict="let_through", reason="r", quote="页码从 1 开始")["task_status"], "rework")
        self.do("implementer", "mark_fixed", task_id=tid, defect_id=d2, note="fixed")
        self.do("implementer", "submit_change", task_id=tid, summary="fixed the other")

    def test_closing_a_defect_refuses_a_paraphrase(self):
        rid, tid, did = self.disputed()
        (note,) = self.s.blocking_notes(tid)
        self.hold(tid)
        for quote in ["页码从1开始", "参数非法时需要报错", "page numbers start at 1"]:
            with self.subTest(quote=quote):
                msg = self.refused("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="let_through",
                                   reason="r", quote=quote)
                self.assertIn("not copied exactly", msg)
        self.assertEqual(self.s.defects(tid)[0]["status"], "disputed")
        self.assertEqual(self.s.task(tid)["status"], "noted")

    def test_closing_a_defect_refuses_a_too_short_quote_or_none(self):
        rid, tid, did = self.disputed()
        (note,) = self.s.blocking_notes(tid)
        self.hold(tid)
        for quote in (" 分页 ", ""):
            self.assertIn("at least 4 characters", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                                verdict="let_through", reason="r", quote=quote))

    def test_a_refusal_needs_no_quote_but_checks_the_one_it_is_given(self):
        rid, tid, did = self.disputed()
        (note,) = self.s.blocking_notes(tid)
        self.hold(tid)
        self.assertIn("not copied exactly", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                         verdict="refuse", reason="r", quote="页码从一开始"))
        self.do("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="refuse", reason="in scope")
        self.assertEqual(self.s.defects(tid)[0]["status"], "open")

    def test_a_ruling_accepts_a_quote_with_different_whitespace(self):
        rid = self.submit("页码从 1 开始，\n参数不合法时  要报错。")
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        did = self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.note(tid, "implementer", text="x", defect_id=did)
        self.rule(tid, verdict="let_through", reason="r", quote="开始， 参数不合法时 要报错")

    def test_a_ruling_refuses_quotes_of_model_written_text(self):
        rid, tid, did = self.disputed()
        (note,) = self.s.blocking_notes(tid)
        self.hold(tid)
        for quote in [CHECKS[1], "this is out of scope", "page 0 returns []"]:  # planner check, the note, defect
            with self.subTest(quote=quote):
                self.assertIn("not copied exactly", self.refused("planner", "rule_note", task_id=tid,
                                                                 note_id=note["id"], verdict="let_through", reason="r",
                                                                 quote=quote))

    def test_a_ruling_accepts_a_quote_from_a_turn_of_the_persons(self):
        rid = self.submit()
        self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="错误信息里要带上非法的参数值")
        self.do("planner", "get_requirement", requirement_id=rid)
        settle(self.s, rid)
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        did = self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.note(tid, "implementer", text="x", defect_id=did)
        self.rule(tid, verdict="refuse", reason="the person said so", quote="要带上非法的参数值")
        self.assertEqual(self.s.memos(rid)[0]["quote"], "要带上非法的参数值")

    def test_a_ruling_accepts_a_quote_from_what_the_person_said_before_the_plan(self):
        rid, tid, did = self.disputed(said="size 为 0 时也要抛 ValueError")
        self.rule(tid, verdict="let_through", reason="the person said it", quote="size 为 0 时也要抛")

    def test_a_ruling_accepts_a_quote_from_a_check_the_person_wrote(self):
        # A check of source `human`: one the person added while answering, or, in a store older than the
        # conversation, added or rewrote when they approved the plan.
        rid, tid, did = self.disputed()
        self.s.db.execute("UPDATE checks SET text = ?, source = 'human' WHERE id = 'C-2'", ("page 小于 1 时抛 ValueError",))
        self.rule(tid, verdict="let_through", reason="the person's check", quote="page 小于 1 时抛")

    def test_a_ruling_accepts_a_quote_from_an_answer_but_not_from_its_question(self):
        rid, tid, did = self.disputed()
        (note,) = self.s.blocking_notes(tid)
        self.hold(tid)
        asked = self.do("planner", "escalate", task_id=tid, question="负数页码算不算非法？", options=["算", "不算"])
        self.assertIn("being asked", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                  verdict="refuse", reason="r"))
        self.answer(asked["decision_id"], 0, note="负数和零都算非法页码")
        self.assertEqual(self.s.task(tid)["status"], "noted", "the answer goes back to the planner, who still rules")
        self.assertIn("not copied exactly", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                         verdict="let_through", reason="r", quote="负数页码算不算非法"))
        self.do("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="refuse", reason="the person said",
                quote="负数和零都算非法")

    def test_rule_note_only_on_a_task_that_waits_for_it(self):
        rid, tid, did = self.disputed()
        (note,) = self.s.blocking_notes(tid)
        self.assertIn("does not wait for a ruling", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                                 verdict="refuse", reason="r"))
        self.hold(tid)
        self.assertIn("not a note on", self.refused("planner", "rule_note", task_id=tid, note_id="M-99",
                                                    verdict="refuse", reason="r"))

    def test_rule_note_needs_reason_and_a_valid_verdict(self):
        rid, tid, did = self.disputed()
        (note,) = self.s.blocking_notes(tid)
        self.hold(tid)
        self.assertIn("reason", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="refuse",
                                             reason=" "))
        self.assertIn("`let_through` or `refuse`", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                                verdict="ask", reason="r"))
        self.assertEqual(self.s.defects(tid)[0]["status"], "disputed")
        self.do("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="refuse", reason="r")
        self.assertEqual(self.s.task(tid)["status"], "rework", "its last note ruled, the task went on")


# ====================================================================================================
# The round cap and the planner's ruling (C4, as refined; v0.12: the limit reaches the planner as a note)
# ====================================================================================================


class RoundCap(StoreCase):
    def rounds_note(self, tid: str) -> dict:
        (note,) = [m for m in self.s.blocking_notes(tid) if m["topic"] == "rounds"]
        return note

    def test_four_rounds_do_not_need_a_ruling(self):
        rid, tid = self.in_review()
        result = self.rounds(tid, ROUND_LIMIT)
        task = self.s.task(tid)
        self.assertEqual((task["round"], task["status"]), (ROUND_LIMIT, "rework"))
        self.assertNotIn("note", result)
        self.assertEqual(self.s.memos(rid), [])
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="round 5 work")

    def test_fifth_request_changes_leaves_the_planner_a_note(self):
        rid, tid = self.ruling_pending()
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"], task["round"]), ("noted", "rework", ROUND_LIMIT + 1))
        note = self.rounds_note(tid)
        self.assertEqual((note["author"], note["kind"]), ("system", "ruling"))
        self.assertIsNone(self.s.open_decision(rid), "the planner rules; nobody asks the person")

    def test_work_is_refused_while_the_ruling_is_pending(self):
        rid, tid = self.ruling_pending()
        self.assertIn("`noted`", self.refused("implementer", "mark_fixed", task_id=tid,
                                              defect_id=self.open_defects(tid)[0], note="x"))
        self.assertIn("`noted`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))

    def test_get_task_shows_what_waits_for_the_ruling(self):
        rid, tid = self.ruling_pending()
        token = self.session(rid, "planner", "ruling", tid)
        view = self.s.act_session(token, "get_task")
        self.assertTrue(view["task"]["waiting_for_ruling"])
        note = self.rounds_note(tid)
        self.assertEqual(view["rulings"], {"waiting": [note["id"]], "goes_on_to": "rework", "refusals_left": 2})
        (seen,) = view["notes"]
        self.assertEqual((seen["id"], seen["from"], seen["topic"], seen["status"]),
                         (note["id"], "system", "rounds", "open"))
        self.assertNotIn("must_ask_the_person_first", seen)

    def test_dismiss_defect_only_while_the_task_waits_for_a_ruling(self):
        rid, tid, did = self.to_rework()
        self.assertIn("only while the task waits for your ruling",
                      self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did, reason="r",
                                   quote="页码从 1 开始"))
        self.assertEqual(self.s.defects(tid)[0]["status"], "open")

    def test_dismiss_defect_during_ruling_closes_it_with_a_verbatim_quote(self):
        rid, tid = self.ruling_pending()
        (did,) = self.open_defects(tid)
        self.assertIn("not copied exactly", self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did,
                                                         reason="beyond", quote="页码从一开始"))
        self.assertIn("reason", self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did, reason=" ",
                                             quote="页码从 1 开始"))
        self.do("planner", "dismiss_defect", task_id=tid, defect_id=did, reason="beyond", quote="页码从 1 开始")
        defect = next(d for d in self.s.defects(tid) if d["id"] == did)
        self.assertEqual((defect["status"], defect["closed_by"], defect["ruling_quote"]),
                         ("closed", "planner", "页码从 1 开始"))
        self.assertEqual(self.s.task(tid)["status"], "noted", "dismissing alone does not end the ruling")
        self.assertIn("only an open defect", self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did,
                                                          reason="r", quote="页码从 1 开始"))

    def test_dismiss_defect_refuses_a_fixed_defect(self):
        rid, tid = self.ruling_pending()
        (did,) = self.open_defects(tid)
        self.s.db.execute("UPDATE defects SET status = 'fixed' WHERE id = ?", (did,))  # forced: nothing fixes while noted
        self.assertIn("`fixed`", self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did, reason="r",
                                              quote="页码从 1 开始"))

    def test_extend_rounds_at_any_time_with_a_reason_and_it_is_kept(self):
        rid, tid, did = self.to_rework()
        self.assertIn("reason", self.refused("planner", "extend_rounds", task_id=tid, reason=""))
        self.assertEqual(self.s.task(tid)["round_limit"], ROUND_LIMIT)
        result = self.do("planner", "extend_rounds", task_id=tid, reason="a large part")
        self.assertEqual((result["round_limit"], self.s.task(tid)["round_limit"]), (ROUND_LIMIT + EXTRA_ROUNDS,) * 2)
        (change,) = self.s.plan_changes(rid)
        self.assertEqual((change["kind"], change["task_id"], change["reason"]), ("rounds", tid, "a large part"))

    def test_letting_the_note_through_grants_two_rounds_and_the_work_goes_on(self):
        rid, tid = self.ruling_pending()
        result = self.rule(tid, verdict="let_through", reason="the rest can be fixed")
        task = self.s.task(tid)
        self.assertEqual((result["task_status"], task["status"], task["round_limit"]),
                         ("rework", "rework", ROUND_LIMIT + 1 + EXTRA_ROUNDS))
        self.fix_all(tid)
        self.submit_and_record(tid, "r5")
        for _ in range(EXTRA_ROUNDS):  # two more request_changes stay within the new limit
            result = self.review_round(tid)
            self.assertEqual(result["status"], "rework")
            self.fix_all(tid)
            self.submit_and_record(tid, f"r{self.s.task(tid)['round']}")
        self.assertEqual(self.s.task(tid)["status"], "in_review")
        self.assertIsNone(self.s.open_decision(rid))

    def test_a_note_on_the_round_limit_cannot_be_refused(self):
        rid, tid = self.ruling_pending()
        self.assertIn("is let through", self.refused("planner", "rule_note", task_id=tid,
                                                     note_id=self.rounds_note(tid)["id"], verdict="refuse", reason="r"))

    def exceeded_twice(self) -> tuple[str, str]:
        rid, tid = self.ruling_pending()
        self.rule(tid, verdict="let_through", reason="more")
        self.fix_all(tid)
        self.submit_and_record(tid, "r5")
        result = self.rounds(tid, EXTRA_ROUNDS + 1)
        self.assertEqual(result["status"], "noted")
        return rid, tid

    def test_exceeding_again_the_planner_must_ask_the_person(self):
        rid, tid = self.exceeded_twice()
        note = self.rounds_note(tid)
        self.assertIsNone(self.s.open_decision(rid), "the system does not ask: only the planner does")
        msg = self.refused("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="let_through", reason="r")
        self.assertIn("more rounds once already", msg)
        self.assertIn("escalate", msg)
        token = self.session(rid, "planner", "ruling", tid)
        (seen,) = [n for n in self.s.act_session(token, "get_task")["notes"] if n["status"] == "open"]
        self.assertIn("more rounds once already", seen["must_ask_the_person_first"])

    def test_the_planners_question_carries_no_effects_and_the_task_keeps_waiting_for_the_ruling(self):
        rid, tid = self.exceeded_twice()
        token = self.session(rid, "planner", "ruling", tid)
        asked = self.s.act_session(token, "escalate", question="验收者一直在提新问题，要继续吗？",
                                   options=["继续", "按现状交付"])
        d = self.decision(rid)
        self.assertEqual((d["id"], d["raised_by"], d["role"], d["task_id"]), (asked["decision_id"], "agy", "planner", tid))
        self.assertEqual(d["options"], ["继续", "按现状交付", ABORT_OPTION], "the planner's own words, and the way out")
        self.assertEqual(self.effects(d["id"]), ["resume", "resume", "abort"], "D2: no option does anything by itself")
        self.assertIn("you carry the answer out", asked["note"])
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "rework"))
        self.assertEqual(self.rounds_note(tid)["decision_id"], d["id"])

    def test_the_person_says_go_on_and_the_planner_carries_it_out(self):
        rid, tid = self.exceeded_twice()
        limit = self.s.task(tid)["round_limit"]
        asked = self.do("planner", "escalate", task_id=tid, question="继续吗？", options=["继续", "停"])
        result = self.answer(asked["decision_id"], 0, note="继续，但别再加新要求")
        self.assertEqual((result["task_status"], self.s.task(tid)["round_limit"]), ("noted", limit),
                         "the answer changed nothing by itself")
        token = self.session(rid, "planner", "ruling", tid)
        (seen,) = [n for n in self.s.act_session(token, "get_task")["notes"] if n["status"] == "open"]
        self.assertEqual(seen["person_asked"], {"question": "继续吗？", "answered": True, "choice": "继续",
                                                "note": "继续，但别再加新要求"})
        self.assertNotIn("must_ask_the_person_first", seen)
        self.s.act_session(token, "rule_note", note_id=seen["id"], verdict="let_through", reason="the person said go on")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["round_limit"]), ("rework", task["round"] + EXTRA_ROUNDS))
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="after the person's answer")

    def test_the_person_says_deliver_as_is_and_the_planner_carries_it_out(self):
        rid, tid = self.exceeded_twice()
        asked = self.do("planner", "escalate", task_id=tid, question="继续吗？", options=["继续", "按现状交付"])
        self.answer(asked["decision_id"], 1)
        # The option the person picked is what they said yes to: the planner quotes it, and the task is accepted.
        self.assertIn("only the person can have work accepted", self.refused(
            "planner", "accept_as_is", task_id=tid, reason="r", quote="页码从 1 开始"), "words from before it stopped")
        result = self.do("planner", "accept_as_is", task_id=tid, reason="the person takes it as it is", quote="按现状交付")
        self.assertEqual((result["status"], self.s.task(tid)["status"]), ("accepted", "accepted"))
        self.assertEqual(self.open_defects(tid), [])
        self.assertEqual({d["closed_by"] for d in self.s.defects(tid) if d["id"] in result["closed"]}, {"human"})
        self.assertEqual(self.s.blocking_notes(tid), [])
        self.do("system", "merge", task_id=tid)

    def test_without_the_persons_word_the_planner_cannot_accept_work(self):
        rid, tid = self.ruling_pending()
        self.assertIn("only the person can have work accepted", self.refused(
            "planner", "accept_as_is", task_id=tid, reason="good enough", quote="参数不合法时要报错"))
        # What it can do alone: dismiss what goes beyond the person's words. Then a reviewer looks again.
        for did in self.open_defects(tid):
            self.do("planner", "dismiss_defect", task_id=tid, defect_id=did, reason="beyond", quote="页码从 1 开始")
        result = self.rule(tid, verdict="let_through", reason="nothing is left")
        self.assertEqual(result["task_status"], "in_review", "nothing left to fix: reviewed again, never just accepted")
        self.assertEqual(self.do("reviewer", "finish_review", task_id=tid, verdict="approve")["status"], "accepted")

    def test_an_option_the_system_wrote_is_not_the_persons_words(self):
        rid, tid = self.exceeded_twice()
        asked = self.do("system", "escalate", task_id=tid, question="git 失败", options=["我已经处理好了，重试"])
        self.answer(asked["decision_id"], 0)
        (did,) = self.open_defects(tid)
        self.assertIn("not copied exactly", self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did,
                                                         reason="r", quote="我已经处理好了"))

    def test_a_note_about_a_defect_is_ruled_with_the_round_limit(self):
        rid, tid = self.ruling_pending()
        (did,) = self.open_defects(tid)
        self.assertIn("`noted`", self.refused("implementer", "leave_note", task_id=tid, kind="ruling", text="x",
                                              defect_id=did), "the planner is ruling: nothing is added meanwhile")


# ====================================================================================================
# Decisions: who asks, what an answer does, abort, requirement-level questions (6.3, C5; v0.12)
# ====================================================================================================


class Decisions(StoreCase):
    def failed_twice(self) -> tuple[str, str, str]:
        rid, tid, did = self.to_rework()
        for i in range(MAX_FAILED_FIXES):
            if i:
                self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
            self.fix_all(tid)
            self.submit_and_record(tid, f"fix{i}")
            result = self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=False, note=f"still [] #{i}")
        self.assertIn("noted", result)
        return rid, tid, did

    def asked(self, question: str = "q", options=("a", "b")) -> tuple[str, str, dict]:
        """A task waiting for the planner's ruling on an implementer's note, and the planner asking the person."""
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        self.note(tid, "implementer", kind="person", text="only the person can say")
        self.hold(tid)
        return rid, tid, self.do("planner", "escalate", task_id=tid, question=question, options=list(options))

    # --- MAX_FAILED_FIXES: the planner decides (D10) ------------------------------------------------

    def test_one_failed_fix_stops_nothing(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.submit_and_record(tid)
        self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=False, note="no")
        self.assertEqual((self.s.task(tid)["status"], self.s.memos(rid)), ("in_review", []))

    def test_max_failed_fixes_leaves_the_planner_a_note_and_asks_nobody(self):
        rid, tid, did = self.failed_twice()
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "in_review"))
        self.assertIsNone(self.s.open_decision(rid), "D10: the person is not asked")
        (note,) = self.s.blocking_notes(tid)
        self.assertEqual((note["author"], note["topic"], note["defect_id"]), ("system", "failed_fix", did))
        self.assertNotIn("still []", note["text"], "the system's note carries no agent's words; the defect does")
        self.assertEqual(self.s.defects(tid)[0]["failed_fixes"], MAX_FAILED_FIXES)

    def test_a_task_waiting_for_a_ruling_refuses_work(self):
        rid, tid, did = self.failed_twice()
        self.assertIn("`noted`", self.refused("reviewer", "finish_review", task_id=tid, verdict="request_changes"))
        self.assertIn("`noted`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))
        self.assertIn("`noted`", self.refused("system", "merge", task_id=tid))

    def test_refusing_gives_one_more_try_and_it_is_a_round(self):
        rid, tid, did = self.failed_twice()
        rnd = self.s.task(tid)["round"]
        result = self.rule(tid, verdict="refuse", reason="check page=0 before slicing")
        task = self.s.task(tid)
        self.assertEqual((result["task_status"], task["status"], task["resume_status"], task["round"]),
                         ("rework", "rework", None, rnd + 1))
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["failed_fixes"], defect["ruling_note"]),
                         ("open", MAX_FAILED_FIXES - 1, "check page=0 before slicing"))
        self.do("implementer", "mark_fixed", task_id=tid, defect_id=did, note="third try")

    def test_letting_through_drops_the_defect_with_a_quote_and_the_review_goes_on(self):
        rid, tid, did = self.failed_twice()
        (note,) = self.s.blocking_notes(tid)
        self.assertIn("at least 4 characters", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                            verdict="let_through", reason="beyond"))
        result = self.rule(tid, verdict="let_through", reason="beyond what was asked", quote="页码从 1 开始")
        self.assertEqual(result["task_status"], "in_review")
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["closed_by"]), ("closed", "planner"))
        self.assertEqual(self.do("reviewer", "finish_review", task_id=tid, verdict="approve")["status"], "accepted")

    def test_the_second_time_the_same_defect_comes_the_planner_must_ask(self):
        rid, tid, did = self.failed_twice()
        self.rule(tid, verdict="refuse", reason="once more")
        self.fix_all(tid)
        self.submit_and_record(tid, "third")
        result = self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=False, note="no")
        self.assertIn("noted", result, "one more try was one more: it is back at once")
        (note,) = self.s.blocking_notes(tid)
        msg = self.refused("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="refuse", reason="again")
        self.assertIn("the second time", msg)
        asked = self.do("planner", "escalate", task_id=tid, question="这一处修了三次还没过，要怎么办？",
                        options=["再修一次", "这一处先不管"])
        self.answer(asked["decision_id"], 1)
        self.do("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="let_through",
                reason="the person lets it go", quote="这一处先不管")
        self.assertEqual((self.s.defects(tid)[0]["status"], self.s.task(tid)["status"]), ("closed", "in_review"))

    # --- what an answer does ----------------------------------------------------------------------

    def test_a_system_question_resumes_where_the_task_was_and_may_add_a_check(self):
        rid, tid = self.in_review()
        asked = self.do("system", "escalate", task_id=tid, question="git 出了问题", options=["我已经处理好了，重试"])
        self.assertEqual(self.s.task(tid)["status"], "escalated")
        result = self.answer(asked["decision_id"], 0, note="好了", new_check="10 万条数据时 1 秒内返回")
        self.assertEqual(result["task_status"], "in_review")
        added = next(c for c in self.s.checks(tid) if c["id"] == result["new_check"])
        self.assertEqual((added["text"], added["source"]), ("10 万条数据时 1 秒内返回", "human"))
        self.report(tid, check=added["id"])  # a person's new check can be cited

    def test_an_old_question_whose_option_did_something_goes_to_the_planner_now(self):
        # A store made before v0.12 may hold an open question with `retry`, `waive`, `extend` or `accept`.
        rid, tid, did = self.to_rework()
        self.s.db.execute("INSERT INTO decisions (id, requirement_id, task_id, question, options, effects, status, "
                          "raised_by, raised_at) VALUES ('Q-1', ?, ?, '修了两次没过', ?, ?, 'open', 'system', 1)",
                          (rid, tid, json.dumps(["这一处不管了，放行", ABORT_OPTION]), json.dumps([f"waive:{did}", "abort"])))
        self.s.db.execute("UPDATE tasks SET status = 'escalated', resume_status = 'rework' WHERE id = ?", (tid,))
        result = self.answer("Q-1", 0)
        self.assertEqual(result["task_status"], "noted")
        self.assertEqual(self.s.defects(tid)[0]["status"], "open", "nothing is done for the person behind the planner")
        (note,) = self.s.blocking_notes(tid)
        self.assertEqual((note["author"], note["topic"]), ("system", "answer"))
        self.assertEqual(self.rule(tid, verdict="let_through", reason="carried out")["task_status"], "rework")

    def test_abort_cascades_to_requirement_and_tasks(self):
        rid, tid, asked = self.asked()
        result = self.answer(asked["decision_id"], 2)
        self.assertEqual(result["requirement_status"], "aborted")
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("aborted", None))
        self.assertIsNone(self.s.open_decision(rid))
        self.assertIn("finished", self.refused("planner", "escalate", task_id=tid, question="q", options=["a", "b"]))
        self.assertIn("`aborted`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))
        self.assertIn("`aborted`", self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                                files=["a.py"], checks=CHECKS))

    def test_abort_keeps_voided_tasks_void(self):
        rid = self.submit()
        old = self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="重做")
        asked = self.do("system", "escalate", requirement_id=rid, question="还要做吗？", options=["做", "不做"])
        self.answer(asked["decision_id"], 2)
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")
        self.assertEqual(self.s.task(old)["status"], "void")

    def test_abort_from_a_system_question(self):
        rid, tid = self.in_review()
        asked = self.do("system", "escalate", task_id=tid, question="git 出了问题", options=["重试"])
        self.answer(asked["decision_id"], 1)
        self.assertEqual((self.s.requirement(rid)["status"], self.s.task(tid)["status"]), ("aborted", "aborted"))

    def test_every_decision_gets_an_abort_option(self):
        made = []
        rid = self.submit()
        made.append(self.do("system", "escalate", requirement_id=rid, question="q", options=["a", "b"])["decision_id"])
        self.answer(made[-1], 0)
        rid, tid = self.in_review()
        made.append(self.do("system", "escalate", task_id=tid, question="merge failed",
                            options=["retry", "give up"])["decision_id"])
        self.answer(made[-1], 0)
        made.append(self.asked()[2]["decision_id"])
        for did in made:
            row = next(d for d in self.s.decisions() if d["id"] == did)
            options, effects = json.loads(row["options"]), json.loads(row["effects"])
            with self.subTest(decision=did):
                self.assertEqual(len(options), len(effects))
                self.assertEqual(effects.count("abort"), 1)
                self.assertEqual(options[effects.index("abort")], ABORT_OPTION)
                self.assertEqual(set(effects), {"resume", "abort"})

    def test_an_option_worded_as_abort_always_aborts(self):
        # 6.3: the system adds the abort option so a person can always stop. A planner that offers
        # an option with the same words must not leave a "终止这个需求" that only resumes.
        rid, _ = self.approved()  # the planner asks this way once the plan is approved (design 5.13)
        asked = self.do("planner", "escalate", requirement_id=rid, question="q",
                        options=["继续", ABORT_OPTION, "换个做法", f"  {ABORT_OPTION} "])
        row = next(d for d in self.s.decisions() if d["id"] == asked["decision_id"])
        options, effects = json.loads(row["options"]), json.loads(row["effects"])
        self.assertEqual(options, ["继续", "换个做法", ABORT_OPTION], "the planner's copies are dropped")
        self.assertEqual(effects, ["resume", "resume", "abort"])

    def test_an_abort_option_does_not_count_towards_two(self):
        rid, _ = self.approved()
        self.assertIn("at least two options", self.refused("planner", "escalate", requirement_id=rid, question="q",
                                                           options=["继续", ABORT_OPTION]))
        self.assertIsNone(self.s.open_decision(rid))

    def test_system_may_escalate_with_one_option(self):
        rid, tid = self.in_review()
        asked = self.do("system", "escalate", task_id=tid, question="git 操作失败：x", options=["我已经处理好了，重试"])
        d = self.decision(rid)
        self.assertEqual((d["id"], d["task_id"], d["raised_by"]), (asked["decision_id"], tid, "scheduler"))
        self.assertEqual(d["options"], ["我已经处理好了，重试", ABORT_OPTION])
        self.assertEqual(self.effects(d["id"]), ["resume", "abort"])
        self.answer(d["id"], 0)
        self.assertEqual(self.s.task(tid)["status"], "in_review")
        self.assertIn("at least", self.refused("system", "escalate", task_id=tid, question="q",
                                               options=[ABORT_OPTION, " "]))
        self.assertIn("at least two options", self.refused("planner", "escalate", task_id=tid, question="q",
                                                           options=["only one"]))

    def test_only_the_planner_asks_the_person(self):
        rid, tid = self.in_review()
        for role in ("implementer", "reviewer"):
            with self.subTest(role=role):
                self.assertEqual(self.refused(role, "escalate", task_id=tid, question="q", options=["a", "b"]),
                                 f"role `{role}` may not escalate")
        self.assertIsNone(self.s.open_decision(rid))

    def test_escalate_on_a_merged_task_asks_about_the_requirement(self):
        rid, tid = self.merged()
        token = self.session(rid, "planner", "report", tid)
        asked = self.s.act_session(token, "escalate", question="报告里要写性能数据吗？", options=["写", "不写"])
        d = self.decision(rid)
        self.assertEqual((d["id"], d["task_id"], d["requirement_id"]), (asked["decision_id"], None, rid))
        self.assertEqual(self.s.task(tid)["status"], "merged", "a merged task is never reopened")
        self.answer(d["id"], 1, note="不用写")
        self.assertEqual(self.s.task(tid)["status"], "merged")
        self.s.act_session(token, "write_report", text="交付了。")
        self.assertEqual(self.s.requirement(rid)["status"], "delivered")

    def test_answer_only_once(self):
        rid, tid, asked = self.asked()
        self.answer(asked["decision_id"], 0)
        self.assertIn("already answered", self.refused("human", "answer_decision", decision_id=asked["decision_id"],
                                                       choice=1))
        self.assertEqual(self.s.task(tid)["status"], "noted")

    def test_answer_validates_the_choice_and_the_decision(self):
        rid, tid, asked = self.asked()
        for choice in [3, -1]:
            with self.subTest(choice=choice):
                self.assertIn("choice must be 0..2", self.refused("human", "answer_decision",
                                                                  decision_id=asked["decision_id"], choice=choice))
        for choice in ["0", True, 0.0]:  # refused by the type check before the handler runs
            with self.subTest(choice=choice):
                self.assertIn("`choice` must be an integer", self.refused("human", "answer_decision",
                                                                          decision_id=asked["decision_id"],
                                                                          choice=choice))
        self.assertIn("no decision Q-99", self.refused("human", "answer_decision", decision_id="Q-99", choice=0))
        self.assertEqual(self.s.open_decision(rid)["id"], asked["decision_id"])

    def test_answer_is_stored_verbatim_and_shown_to_agents(self):
        rid, tid, asked = self.asked("用哪种异常？", ("ValueError", "TypeError"))
        note = "  用 ValueError，\n消息写中文  "
        self.answer(asked["decision_id"], 0, note=note)
        row = next(d for d in self.s.decisions(rid) if d["id"] == asked["decision_id"])
        self.assertEqual((row["status"], row["choice"], row["note"]), ("answered", "ValueError", note))
        token = self.session(rid, "planner", "ruling", tid)
        answers = self.s.act_session(token, "get_task")["human_answers"]
        self.assertEqual([(a["question"], a["choice"], a["note"]) for a in answers], [("用哪种异常？", "ValueError", note)])

    def test_escalate_needs_a_question_and_two_options(self):
        rid, _ = self.approved()
        self.assertIn("write the question", self.refused("planner", "escalate", requirement_id=rid, question=" ",
                                                         options=["a", "b"]))
        self.assertIn("at least two options", self.refused("planner", "escalate", requirement_id=rid, question="q",
                                                           options=["a", "  ", ""]))
        self.assertIsNone(self.s.open_decision(rid))

    def test_only_one_open_decision_per_requirement(self):
        rid, tid, asked = self.asked()
        self.assertIn("already waiting for a person", self.refused("planner", "escalate", requirement_id=rid,
                                                                   question="q2", options=["a", "b"]))

    def test_escalate_refused_on_a_finished_task_or_requirement(self):
        rid = self.submit()
        void = self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="换个做法")
        self.assertIn("`void`", self.refused("system", "escalate", task_id=void, question="q", options=["a", "b"]))
        self.assertIsNone(self.s.open_decision(rid))
        rid, tid = self.merged()
        self.do("planner", "write_report", requirement_id=rid, text="done")
        self.assertIn("finished", self.refused("planner", "escalate", requirement_id=rid, question="q",
                                               options=["a", "b"]))

    # --- requirement-level decisions (C5) -----------------------------------------------------

    def test_planner_asks_before_creating_a_task(self):
        # v0.12, stage 3 (design 5.13): before the plan the planner asks in the conversation, with no options.
        rid = self.submit(settled=False)
        token = self.session(rid, "planner", "converse")
        asked = self.s.act_session(token, "reply", kind="ask", text="非法参数时抛 ValueError 还是 TypeError？")
        self.assertEqual((asked["status"], self.s.requirement(rid)["status"]), ("talking", "talking"))
        self.assertIsNone(self.s.open_decision(rid))
        self.assertIn("`talking`", self.refused_session(token, "create_task", title="t", spec="s", files=["a.py"],
                                                        checks=CHECKS))
        self.assertIsNone(self.s.current_task(rid))
        self.assertIn("ask with reply", self.refused_session(
            token, "escalate", question="非法参数时抛 ValueError 还是 TypeError？", options=["ValueError", "TypeError"]))

    def test_the_persons_answer_lets_the_planner_create_its_task(self):
        rid = self.submit(settled=False)
        self.do("planner", "reply", requirement_id=rid, kind="ask", text="用哪种异常？")
        result = self.do("human", "say", requirement_id=rid, text="ValueError，消息写清楚")
        self.assertEqual((result["status"], self.s.requirement(rid)["status"]), ("draft", "draft"))
        token = self.session(rid, "planner", "plan")
        seen = self.s.act_session(token, "get_requirement")
        self.assertEqual([(t["who"], t["text"]) for t in seen["conversation"]["turns"]],
                         [("planner", "用哪种异常？"), ("person", "ValueError，消息写清楚")])
        self.assertEqual(seen["human_answers"], [])
        self.assertIsNone(seen["open_question"])
        self.s.act_session(token, "reply", kind="settled", reading="paginate; bad arguments raise ValueError")
        scan(self.s, rid)  # design 5.14: the reviewer's scan comes between the settled direction and the plan
        self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")

    def test_a_question_on_the_requirement_itself_holds_the_plan_until_it_is_answered(self):
        # The system asks about its own failures on a requirement, also before the plan.
        rid = self.submit()
        asked = self.do("system", "escalate", requirement_id=rid, question="规划者卡住了，再试一次吗？", options=["再试"])
        token = self.session(rid, "planner", "plan")
        self.assertIn("still open", self.refused_session(token, "create_task", title="t", spec="s", files=["a.py"],
                                                         checks=CHECKS))
        result = self.answer(asked["decision_id"], 0, note="再试，别拆太细")
        self.assertNotIn("task_status", result)
        seen = self.s.act_session(token, "get_requirement")
        self.assertEqual([(a["choice"], a["note"], a["task_id"]) for a in seen["human_answers"]],
                         [("再试", "再试，别拆太细", None)])
        self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")

    def test_get_requirement_shows_the_open_question(self):
        rid = self.submit()
        asked = self.do("system", "escalate", requirement_id=rid, question="用哪种异常？", options=["a", "b"])
        seen = self.do("planner", "get_requirement", requirement_id=rid)
        self.assertEqual(seen["open_question"], {"decision_id": asked["decision_id"], "question": "用哪种异常？"})

    def test_new_check_refused_on_a_requirement_level_answer(self):
        rid = self.submit()
        asked = self.do("system", "escalate", requirement_id=rid, question="q", options=["a", "b"])
        msg = self.refused("human", "answer_decision", decision_id=asked["decision_id"], choice=0,
                           new_check="一条检查项")
        self.assertIn("about the requirement, not a task", msg)
        self.assertEqual(self.s.open_decision(rid)["id"], asked["decision_id"], "the refused answer changed nothing")
        self.assertEqual(self.s._all("SELECT * FROM checks"), [])

    def test_requirement_level_abort_from_draft(self):
        rid = self.submit()
        asked = self.do("system", "escalate", requirement_id=rid, question="q", options=["a", "b"])
        self.answer(asked["decision_id"], 2)
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")

    def test_requirement_level_answer_note_is_quotable(self):
        rid = self.submit()
        asked = self.do("system", "escalate", requirement_id=rid, question="q", options=["a", "b"])
        self.answer(asked["decision_id"], 0, note="空列表时返回空列表即可")
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        did = self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.note(tid, "implementer", text="x", defect_id=did)
        self.rule(tid, verdict="let_through", reason="r", quote="返回空列表即可")


# ====================================================================================================
# Delivery (5.6 row 写交付报告)
# ====================================================================================================


class Delivery(StoreCase):
    def test_write_report_refused_before_approval(self):
        rid = self.submit()
        self.assertIn("`draft`", self.refused("planner", "write_report", requirement_id=rid, text="done"))

    def test_write_report_refused_until_every_task_is_merged(self):
        rid, tid = self.in_review()
        msg = self.refused("planner", "write_report", requirement_id=rid, text="done")
        self.assertIn("not merged yet", msg)
        self.assertIn(tid, msg)
        self.do("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.assertIn(tid, self.refused("planner", "write_report", task_id=tid, text="done"))

    def test_write_report_needs_text(self):
        rid, tid = self.merged()
        self.assertIn("needs text", self.refused("planner", "write_report", task_id=tid, text=" "))

    def test_write_report_delivers(self):
        rid, tid = self.merged()
        token = self.session(rid, "planner", "report", tid)
        self.assertEqual(self.s.act_session(token, "write_report", text=" 交付了 paginate。 ")["status"], "delivered")
        req = self.s.requirement(rid)
        self.assertEqual((req["status"], req["report"]), ("delivered", "交付了 paginate。"))
        self.assertEqual(self.refused("planner", "write_report", requirement_id=rid, text="again"),
                         f"requirement {rid} is already delivered; its report is written")

    def test_voided_tasks_do_not_block_the_report(self):
        rid = self.submit()
        self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="重做")
        self.do("planner", "get_requirement", requirement_id=rid)
        settle(self.s, rid)
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.do("system", "merge", task_id=tid)
        self.assertEqual(self.do("planner", "write_report", requirement_id=rid, text="ok")["status"], "delivered")


# ====================================================================================================
# Sessions and tokens (5.6 last row, C2, C3)
# ====================================================================================================


class Sessions(StoreCase):
    def test_unknown_token_is_refused_and_logged(self):
        with self.assertRaises(RuleError) as caught:
            self.s.act_session("not-a-token", "get_task")
        self.assertEqual(str(caught.exception), "unknown session token")
        event = self.last_event()
        self.assertEqual((event["actor"], event["role"], event["action"], event["ok"]),
                         ("unknown", "unknown", "get_task", 0))

    def test_bound_arguments_are_refused(self):
        rid, tid = self.in_review()
        token = self.session(rid, "reviewer", "review", tid)
        for key in ("task_id", "requirement_id"):
            with self.subTest(key=key):
                msg = self.refused_session(token, "finish_review", verdict="approve", **{key: tid})
                self.assertIn("fixed by your session", msg)
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_a_new_session_revokes_the_old_token(self):
        rid, tid = self.in_review()
        old = self.session(rid, "reviewer", "review", tid)
        self.s.act_session(old, "get_task")
        self.session(rid, "reviewer", "review", tid)
        msg = self.refused_session(old, "finish_review", verdict="approve")
        self.assertIn("revoked", msg)
        self.assert_refusal_logged("reviewer", "finish_review", msg)
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_revoke_sessions_and_end_session_invalidate_tokens(self):
        rid, tid = self.in_review()
        token = self.session(rid, "reviewer", "review", tid)
        self.do("system", "set_session_process", requirement_id=rid, token=token, pgid=4242, proc_start="x")
        revoked = self.do("system", "revoke_sessions", requirement_id=rid)["revoked"]
        self.assertEqual([(s["pgid"], s["proc_start"]) for s in revoked], [(4242, "x")])
        self.assertIn("revoked", self.refused_session(token, "get_task"))
        token = self.session(rid, "reviewer", "review", tid)
        self.do("system", "end_session", requirement_id=rid, token=token, ok=True)
        self.assertIn("revoked", self.refused_session(token, "get_task"))

    def test_begin_session_returns_revoked_processes(self):
        rid, tid = self.in_review()
        token = self.session(rid, "reviewer", "review", tid)
        self.do("system", "set_session_process", requirement_id=rid, token=token, pgid=99, proc_start="t0")
        begun = self.do("system", "begin_session", requirement_id=rid, task_id=tid, agent="codex", role="reviewer",
                        purpose="review")
        self.assertEqual([s["pgid"] for s in begun["revoked"]], [99])

    def test_sessions_on_other_requirements_stay_valid(self):
        r1, r2 = self.submit(), self.submit("另一个需求")
        t1 = self.session(r1, "planner", "plan")
        self.session(r2, "planner", "plan")
        self.s.act_session(t1, "get_requirement")

    def test_progress_is_recorded(self):
        rid, tid = self.in_review()
        token = self.session(rid, "reviewer", "review", tid)
        self.s.act_session(token, "finish_review", verdict="approve")
        ended = self.do("system", "end_session", requirement_id=rid, token=token, ok=True)
        self.assertEqual((ended["progressed"], ended["stalls"]), (True, 0))

    def test_max_stalls_leaves_the_planner_a_note(self):
        # D11: a reviewer (or an implementer) going nowhere used to ask the person. Now the planner decides.
        rid, tid = self.in_review()
        for i in range(MAX_STALLS):
            token = self.session(rid, "reviewer", "review", tid)
            ended = self.do("system", "end_session", requirement_id=rid, token=token, ok=True,
                            final_text=f"I looked around #{i}")
            self.assertEqual((ended["progressed"], ended["stalls"]), (False, i + 1))
        self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(rid))
        (note,) = self.s.blocking_notes(tid)
        self.assertEqual((note["id"], note["author"], note["topic"]), (ended["noted"], "system", "stalled"))
        self.assertNotIn("I looked around", note["text"], "an agent's words never reach the system's note")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "in_review"))
        # Either ruling has it tried again where it was: a refusal does not send a stalled review to the implementer.
        self.assertEqual(self.rule(tid, verdict="refuse", reason="run the tests first")["task_status"], "in_review")

    def test_the_second_time_a_task_stalls_the_planner_must_ask(self):
        rid, tid = self.in_review()
        for again in (False, True):
            for _ in range(MAX_STALLS):
                ended = self.do("system", "end_session", requirement_id=rid,
                                token=self.session(rid, "reviewer", "review", tid), ok=True)
            self.assertIn("noted", ended)
            (note,) = self.s.blocking_notes(tid)
            if not again:
                self.rule(tid, verdict="let_through", reason="once more")
        self.assertIn("the second time", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                      verdict="let_through", reason="again"))

    def test_the_planners_own_sessions_going_nowhere_ask_the_person(self):
        # Nobody is left among the agents to decide about the planner: the system's own question stays.
        rid, tid = self.in_review()
        self.note(tid, "reviewer", text="a problem no check covers")
        self.hold(tid)
        for i in range(MAX_STALLS):
            ended = self.do("system", "end_session", requirement_id=rid,
                            token=self.session(rid, "planner", "ruling", tid), ok=True)
        d = self.decision(rid)
        self.assertEqual((d["id"], d["task_id"], d["raised_by"]), (ended["escalated"], tid, "system"))
        last = self.s.sessions(rid)[-1]
        self.assertEqual(d["question"], f"连续 {MAX_STALLS} 次尝试都没有任何进展，可能卡住了。要再试一次吗？")
        self.assertEqual(d["detail"], f"最后一次：agy / ruling，会话 #{last['n']}")
        self.assertEqual(self.effects(d["id"]), ["resume", "abort"])
        self.assertEqual(self.s.task(tid)["status"], "noted", "it still waits for the ruling")
        self.choose(rid, "resume")
        self.assertEqual(self.s.task(tid)["status"], "noted")
        self.assertEqual(self.s.stalls(rid), 0, "a person's answer resets the count")

    def test_stall_on_a_requirement_without_a_task(self):
        rid = self.submit()
        for _ in range(MAX_STALLS):
            ended = self.do("system", "end_session", requirement_id=rid, token=self.session(rid, "planner", "plan"),
                            ok=True)
        d = self.decision(rid)
        self.assertEqual((d["id"], d["task_id"]), (ended["escalated"], None))

    def test_a_review_without_a_verdict_is_no_progress_even_with_defects(self):
        rid, tid = self.in_review()
        for i in range(MAX_STALLS):
            token = self.session(rid, "reviewer", "review", tid)
            self.s.act_session(token, "report_defect", check_id=self.check_ids(tid)[0], file="pager.py",
                               summary=f"edge case {i}")
            ended = self.do("system", "end_session", requirement_id=rid, token=token, ok=True)
            self.assertEqual((ended["progressed"], ended["stalls"]), (False, i + 1))
        self.assertIn("noted", ended)
        self.assertEqual(self.s.task(tid)["resume_status"], "in_review")

    def test_a_review_that_left_the_planner_a_note_is_progress_without_a_verdict(self):
        rid, tid = self.in_review()
        token = self.session(rid, "reviewer", "review", tid)
        self.s.act_session(token, "leave_note", kind="ruling", text="no check covers the empty list")
        ended = self.do("system", "end_session", requirement_id=rid, token=token, ok=True)
        self.assertEqual((ended["progressed"], ended["stalls"]), (True, 0))

    def test_a_session_that_only_informs_the_planner_has_moved_nothing(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        token = self.session(rid, "implementer", "implement", tid)
        self.s.act_session(token, "leave_note", kind="info", text="I looked at the files")
        ended = self.do("system", "end_session", requirement_id=rid, token=token, ok=True)
        self.assertEqual((ended["progressed"], ended["stalls"]), (False, 1))

    def test_a_review_that_reaches_a_verdict_is_progress(self):
        rid, tid = self.in_review()
        token = self.session(rid, "reviewer", "review", tid)
        self.s.act_session(token, "report_defect", check_id=self.check_ids(tid)[0], file="pager.py", summary="x")
        self.s.act_session(token, "finish_review", verdict="request_changes")
        ended = self.do("system", "end_session", requirement_id=rid, token=token, ok=True)
        self.assertEqual((ended["progressed"], ended["stalls"]), (True, 0))

    def test_an_interrupted_session_ends_the_stall_streak(self):
        rid, tid = self.in_review()
        self.do("system", "end_session", requirement_id=rid, token=self.session(rid, "reviewer", "review", tid), ok=True)
        self.assertEqual(self.s.stalls(rid), 1)
        self.session(rid, "reviewer", "review", tid)  # never ended: its scheduler died
        self.assertEqual(self.s.stalls(rid), 0, "an unfinished session is the newest; nothing stalls after it")
        ended = self.do("system", "end_session", requirement_id=rid,
                        token=self.session(rid, "reviewer", "review", tid), ok=True)  # revokes the interrupted one
        self.assertEqual((ended["progressed"], ended["stalls"]), (False, 1))
        self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(rid))
        self.assertIsNone(self.s.sessions(rid)[1]["ended"])

    def test_progress_between_sessions_ends_the_stall_streak(self):
        rid, tid = self.in_review()
        self.do("system", "end_session", requirement_id=rid, token=self.session(rid, "reviewer", "review", tid), ok=True)
        # between the two sessions the state moves outside any session (e.g. a recovered commit, a defect)
        self.report(tid, summary="filed between sessions")
        ended = self.do("system", "end_session", requirement_id=rid,
                        token=self.session(rid, "reviewer", "review", tid), ok=True)
        self.assertEqual((ended["progressed"], ended["stalls"]), (False, 1))
        self.assertNotIn("escalated", ended)
        ended = self.do("system", "end_session", requirement_id=rid,
                        token=self.session(rid, "reviewer", "review", tid), ok=True)
        self.assertEqual(ended["stalls"], 2, "with nothing moving in between, the streak grows again")
        self.assertIn("noted", ended)

    def test_end_session_with_unknown_token_is_refused(self):
        rid = self.submit()
        self.assertIn("unknown session token", self.refused("system", "end_session", requirement_id=rid,
                                                            token="nope", ok=True))


# ====================================================================================================
# Argument types and path ownership (safeguards after review)
# ====================================================================================================


class Arguments(StoreCase):
    def test_a_string_where_a_list_belongs_is_refused(self):
        # "ab" iterated would be two one-letter checks and slip past "at least two checks".
        rid = self.submit()
        msg = self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s", files="pager.py",
                           checks=CHECKS)
        self.assertEqual(msg, "`files` must be a list of strings, got str")
        msg = self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s", files=FILES,
                           checks="ab")
        self.assertEqual(msg, "`checks` must be a list of strings, got str")
        self.assertIn("list of strings", self.refused("planner", "create_task", requirement_id=rid, title="t",
                                                      spec="s", files=FILES, checks=["one", 2]))
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        self.assertIsNone(self.s.current_task(rid))

    def test_escalate_options_must_be_a_list(self):
        rid, tid = self.in_review()
        self.assertEqual(self.refused("planner", "escalate", task_id=tid, question="q", options="ab"),
                         "`options` must be a list of strings, got str")
        self.assertIn("`question` must be a string", self.refused("planner", "escalate", task_id=tid,
                                                                  question=["q"], options=["a", "b"]))
        self.assertIsNone(self.s.open_decision(rid))
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_a_non_bool_where_a_bool_belongs_is_refused(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.submit_and_record(tid, "def")
        for passed in ["yes", 1, 0, None]:
            with self.subTest(passed=passed):
                self.assertEqual(self.refused("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=passed,
                                              note="x"),
                                 f"`passed` must be true or false, got {type(passed).__name__}")
        self.assertEqual(self.s.defects(tid)[0]["status"], "fixed")
        rid2 = self.submit("另一个需求")
        token = self.session(rid2, "planner", "plan")
        self.assertIn("`ok` must be true or false", self.refused("system", "end_session", requirement_id=rid2,
                                                                 token=token, ok="true"))

    def test_a_wrong_type_refusal_is_logged_with_the_session(self):
        rid = self.submit()
        token = self.session(rid, "planner", "plan")
        n = self.s.sessions(rid)[-1]["n"]
        msg = self.refused_session(token, "create_task", title="t", spec="s", files="pager.py", checks=CHECKS)
        event = self.assert_refusal_logged("planner", "create_task", msg, session=n)
        self.assertEqual(json.loads(event["detail"])["args"]["files"], "pager.py")

    def test_handler_errors_become_logged_bad_arguments(self):
        rid, tid = self.in_review()
        # an object where a mapping of strings belongs, and a missing required argument
        self.assertIn("must be", self.refused("human", "say", requirement_id=rid, text=["C-1"]))
        msg = self.refused("reviewer", "verify_fix", task_id=tid, defect_id="D-1")
        self.assertTrue(msg.startswith("bad arguments for verify_fix"), msg)

    def test_owns_normalises_paths(self):
        files = ["pager.py", "tests/"]
        for path in ["pager.py", "./pager.py", " pager.py ", "tests/a.py", "tests/unit/../b.py", "tests//c.py",
                     "src/../pager.py"]:
            with self.subTest(path=path):
                self.assertTrue(owns(files, path))
        for path in ["tests/../secret.py", "tests/../../x.py", "../pager.py", "/pager.py", "/tests/a.py", "..",
                     "tests", "tests/..", "other.py", "pager.py/../other.py"]:
            with self.subTest(path=path):
                self.assertFalse(owns(files, path))

    def test_report_defect_no_longer_sends_a_reviewer_to_the_person_for_a_file_outside_the_list(self):
        # Before v0.12 this was refused with "call escalate instead": a question to the person for what the
        # reviewer could simply report.
        rid, tid = self.in_review()
        made = self.do("reviewer", "report_defect", task_id=tid, check_id="C-1", file="docs/usage.md", summary="x")
        self.assertEqual(made["status"], "open")
        self.assertEqual(self.s.decisions(rid), [])


# ====================================================================================================
# Events and durability (G3, G4)
# ====================================================================================================


class Durability(StoreCase):
    def test_every_attempt_is_logged_allowed_or_not(self):
        rid = self.submit()
        self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s", files=[], checks=CHECKS)
        self.plan(rid)
        events = [(e["actor"], e["role"], e["action"], e["ok"]) for e in self.s.events()]
        self.assertEqual(events, [("person", "human", "submit_requirement", 1), ("agy", "planner", "reply", 1),
                                  ("scheduler", "system", "begin_scan", 1), ("codex", "reviewer", "report_scan", 1),
                                  ("agy", "planner", "create_task", 0), ("agy", "planner", "create_task", 1)])
        detail = json.loads(self.s.events()[-1]["detail"])
        self.assertEqual(detail["result"]["task_id"], "T-1")
        self.assertEqual(detail["args"]["files"], FILES)

    def test_bad_arguments_are_logged_as_refusals(self):
        rid = self.submit()
        msg = self.refused("planner", "create_task", requirement_id=rid, title="t")
        self.assertIn("bad arguments for create_task", msg)
        self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s", files=["a"], checks=CHECKS,
                     priority="high")

    def test_a_refusal_rolls_back_partial_writes(self):
        rid = self.submit()
        self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        # set_check marks the check dropped, then finds the task left with one: the mark must not stay.
        self.assertIn("at least two", self.refused("planner", "set_check", requirement_id=rid, op="drop",
                                                   check_id="C-1", reason="r"))
        self.assertEqual([(c["status"], c["source"]) for c in self.s.checks("T-1", active_only=False)],
                         [("active", "planner"), ("active", "planner")])

    def test_state_survives_reopening_the_store(self):
        rid, tid = self.ruling_pending()
        token = self.session(rid, "planner", "ruling", tid)
        events = len(self.s.events())
        self.reopen()
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"], task["round"]), ("noted", "rework", ROUND_LIMIT + 1))
        self.assertEqual(len(self.s.events()), events)
        self.assertIn("`noted`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))
        (note,) = self.s.blocking_notes(tid)
        self.s.act_session(token, "rule_note", note_id=note["id"], verdict="let_through", reason="survived a restart")
        self.reopen()
        self.assertEqual((self.s.task(tid)["status"], self.s.task(tid)["ruled"]), ("rework", 1))
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="after restart")
        self.reopen()
        self.assertTrue(self.s.task(tid)["pending_submission"], "a submission survives a crash before commit")
        self.do("system", "record_change", task_id=tid, sha="r5", author="dsh")
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_open_decision_survives_reopening_and_can_be_answered(self):
        rid, tid = self.in_review()
        asked = self.do("system", "escalate", task_id=tid, question="q", options=["a", "b"])
        self.reopen()
        self.assertEqual(self.s.open_decision(rid)["id"], asked["decision_id"])
        self.assertEqual(self.s.task(tid)["resume_status"], "in_review")
        self.answer(asked["decision_id"], 0)
        self.reopen()
        self.assertEqual(self.s.task(tid)["status"], "in_review")
        self.assertIsNone(self.s.open_decision(rid))

    def test_stall_count_survives_reopening(self):
        rid, tid = self.in_review()
        self.do("system", "end_session", requirement_id=rid, token=self.session(rid, "reviewer", "review", tid), ok=True)
        self.reopen()
        self.assertEqual(self.s.stalls(rid), 1)
        ended = self.do("system", "end_session", requirement_id=rid,
                        token=self.session(rid, "reviewer", "review", tid), ok=True)
        self.assertIn("noted", ended)

    def test_revoked_token_stays_revoked_after_reopening(self):
        rid, tid = self.in_review()
        old = self.session(rid, "reviewer", "review", tid)
        self.session(rid, "reviewer", "review", tid)
        self.reopen()
        self.assertIn("revoked", self.refused_session(old, "finish_review", verdict="approve"))

    def test_ids_continue_after_reopening(self):
        self.submit()
        self.reopen()
        self.assertEqual(self.submit(), "R-2")


if __name__ == "__main__":
    unittest.main()
