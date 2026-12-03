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
    "replan": {"human"},
    "get_requirement": {"planner", "reviewer", "researcher", "system"},  # the reviewer: in the plan check (design 5.10)
    "get_task": {"planner", "implementer", "reviewer", "system"},
    "start_work": {"system"},
    "record_change": {"system"},
    "merge": {"system"},
    "submit_change": {"implementer"},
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
    "answer_decision": {"human"},
    "begin_session": {"system"},
    "revoke_sessions": {"system"},
    "set_session_process": {"system"},
    "end_session": {"system"},
    "repair_pauses": {"system"},
    # Direction 3 (design 5.7, 5.9, 7.3)
    "accept_delivery": {"human", "system"},
    "send_back": {"human"},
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

    def submit(self, text: str = REQ) -> str:
        return self.do("human", "submit_requirement", text=text)["requirement_id"]

    def plan(self, rid: str, files=None, checks=None) -> str:
        return self.do("planner", "create_task", requirement_id=rid, title="paginate",
                       spec="Write paginate() in pager.py with tests.", files=list(files or FILES),
                       checks=list(checks or CHECKS))["task_id"]

    def approved(self, **approve) -> tuple[str, str]:
        rid = self.submit()
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid, **approve)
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

    def disputed(self, **approve) -> tuple[str, str, str]:
        rid, tid, did = self.to_rework(**approve)
        self.do("implementer", "dispute_defect", task_id=tid, defect_id=did, reason="this is out of scope")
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
        """A task whose 5th request_changes exceeded the round limit of 4."""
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

    def test_added_check_is_stored_as_typed_with_source_human(self):
        typed = "  负数 page 要抛 ValueError，并在消息里写明 page 的值  "
        result = self.do("human", "approve_plan", requirement_id=self.rid, add=[typed])
        (cid,) = result["added"]
        check = next(c for c in self.s.checks(self.tid) if c["id"] == cid)
        self.assertEqual((check["text"], check["source"], check["task_id"]), (typed, "human", self.tid))

    def test_edited_check_becomes_human(self):
        self.do("human", "approve_plan", requirement_id=self.rid, edit={self.c2: "page < 1 raises ValueError('page')"})
        check = next(c for c in self.s.checks(self.tid) if c["id"] == self.c2)
        self.assertEqual((check["text"], check["source"]), ("page < 1 raises ValueError('page')", "human"))
        untouched = next(c for c in self.s.checks(self.tid) if c["id"] == self.c1)
        self.assertEqual(untouched["source"], "planner")

    def test_dropped_check_is_kept_but_inactive_and_cannot_be_cited(self):
        self.do("human", "approve_plan", requirement_id=self.rid, drop=[self.c1], add=["size < 1 raises ValueError"])
        statuses = {c["id"]: c["status"] for c in self.s.checks(self.tid, active_only=False)}
        self.assertEqual(statuses[self.c1], "dropped")
        self.assertEqual(len(self.s.checks(self.tid)), 2)
        self.do("system", "start_work", task_id=self.tid)
        self.submit_and_record(self.tid)
        self.assertIn("not an acceptance check", self.refused("reviewer", "report_defect", task_id=self.tid,
                                                              check_id=self.c1, file="pager.py", summary="x"))

    def test_approve_refuses_to_leave_fewer_than_two_active_checks_and_changes_nothing(self):
        msg = self.refused("human", "approve_plan", requirement_id=self.rid, drop=[self.c1],
                           edit={self.c2: "rewritten"})
        self.assertIn("at least two", msg)
        checks = self.s.checks(self.tid, active_only=False)
        self.assertEqual([(c["status"], c["source"], c["text"]) for c in checks],
                         [("active", "planner", CHECKS[0]), ("active", "planner", CHECKS[1])])
        self.assertEqual(self.s.requirement(self.rid)["status"], "awaiting_approval")

    def test_approve_may_drop_both_checks_when_adding_two(self):
        self.do("human", "approve_plan", requirement_id=self.rid, drop=[self.c1, self.c2], add=["first", "second"])
        self.assertEqual([(c["text"], c["source"]) for c in self.s.checks(self.tid)],
                         [("first", "human"), ("second", "human")])

    def test_approve_refuses_unknown_or_foreign_checks(self):
        other = self.submit("另一个需求")
        other_tid = self.plan(other)
        foreign = self.check_ids(other_tid)[0]
        self.assertIn("not an active check of this plan",
                      self.refused("human", "approve_plan", requirement_id=self.rid, drop=[foreign]))
        self.assertIn("not an active check of this plan",
                      self.refused("human", "approve_plan", requirement_id=self.rid, edit={"C-99": "x"}))
        self.assertEqual(len(self.s.checks(other_tid)), 2)

    def test_approve_refuses_blank_added_or_edited_checks(self):
        self.assertIn("needs text", self.refused("human", "approve_plan", requirement_id=self.rid, add=["  "]))
        self.assertIn("drop it instead", self.refused("human", "approve_plan", requirement_id=self.rid,
                                                      edit={self.c1: " "}))

    def test_replan_stores_note_verbatim_and_voids_tasks_without_deleting(self):
        note = "  检查项没覆盖 size < 1。\n另外 tests/ 目录不要动。 "
        result = self.do("human", "replan", requirement_id=self.rid, note=note)
        self.assertEqual(result["voided"], [self.tid])
        self.assertEqual(self.s.requirement(self.rid)["status"], "draft")
        self.assertEqual(self.s.task(self.tid)["status"], "void")
        self.assertEqual(len(self.s.checks(self.tid, active_only=False)), 2, "voided task keeps its checks")
        (stored,) = self.s.notes(self.rid)
        self.assertEqual((stored["kind"], stored["text"]), ("replan", note))

    def test_replan_needs_a_reason(self):
        self.assertIn("say why", self.refused("human", "replan", requirement_id=self.rid, note="  "))
        self.assertEqual(self.s.task(self.tid)["status"], "todo")

    def test_replan_only_while_awaiting_approval(self):
        self.do("human", "approve_plan", requirement_id=self.rid)
        self.assertIn("only a plan awaiting approval can be sent back",
                      self.refused("human", "replan", requirement_id=self.rid, note="redo"))
        self.assertEqual(self.s.task(self.tid)["status"], "todo")

    def test_after_replan_a_new_task_can_be_created_and_planner_sees_history(self):
        note = "检查项没覆盖 size < 1"
        self.do("human", "replan", requirement_id=self.rid, note=note)
        token = self.session(self.rid, "planner", "plan")
        seen = self.s.act_session(token, "get_requirement")
        self.assertEqual(seen["requirement"]["text"], REQ)
        self.assertEqual([(n["kind"], n["text"]) for n in seen["human_notes"]], [("replan", note)])
        (old,) = seen["plans"]
        self.assertEqual((old["task_id"], old["status"]), (self.tid, "void"))
        self.assertEqual([c["text"] for c in old["checks"]], CHECKS)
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
        self.do("human", "replan", requirement_id=rid, note="redo it")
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

    def test_report_defect_must_cite_a_check_of_this_task_and_suggests_escalate(self):
        rid, tid = self.in_review()
        other = self.submit("另一个需求")
        foreign = self.check_ids(self.plan(other))[0]
        for check in ["C-99", foreign]:
            msg = self.refused("reviewer", "report_defect", task_id=tid, check_id=check, file="pager.py", summary="x")
            self.assertIn("not an acceptance check", msg)
            self.assertIn("escalate", msg)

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
    def test_dispute_marks_defect_disputed_with_reason(self):
        rid, tid, did = self.disputed()
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["disputed"], defect["dispute_reason"]),
                         ("disputed", 1, "this is out of scope"))
        self.assertTrue(self.s.has_disputes(tid))

    def test_dispute_needs_a_reason(self):
        rid, tid, did = self.to_rework()
        self.assertIn("say why", self.refused("implementer", "dispute_defect", task_id=tid, defect_id=did, reason=""))

    def test_dispute_only_in_rework(self):
        rid, tid = self.in_review()
        did = self.report(tid)
        self.assertIn("`in_review`", self.refused("implementer", "dispute_defect", task_id=tid, defect_id=did,
                                                  reason="x"))

    def test_dispute_only_an_open_defect(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.assertIn("only an open defect", self.refused("implementer", "dispute_defect", task_id=tid,
                                                          defect_id=did, reason="x"))

    def test_dispute_once_per_defect(self):
        rid, tid, did = self.disputed()
        self.assertIn("disputed once already", self.refused("implementer", "dispute_defect", task_id=tid,
                                                            defect_id=did, reason="again"))
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold", reason="in scope",
                quote="参数不合法时要报错")
        self.assertEqual(self.s.defects(tid)[0]["status"], "open")
        self.assertIn("disputed once already", self.refused("implementer", "dispute_defect", task_id=tid,
                                                            defect_id=did, reason="still out of scope"))

    def test_c1_submit_change_refused_while_a_defect_is_disputed(self):
        rid, tid, did = self.disputed()
        msg = self.refused("implementer", "submit_change", task_id=tid, summary="done")
        self.assertIn("under dispute", msg)
        self.assertIn(did, msg)
        self.assertIsNone(self.s.task(tid)["pending_submission"])

    def test_submit_refusal_offers_a_dispute_only_for_undisputed_defects(self):
        rid, tid, did = self.disputed()
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold", reason="in scope",
                quote="页码从 1 开始")
        msg = self.refused("implementer", "submit_change", task_id=tid, summary="done")
        self.assertIn(did, msg)
        self.assertNotIn("dispute_defect", msg, "an upheld defect cannot be disputed again")
        rid, tid, did = self.to_rework()
        self.assertIn("(or dispute_defect, once per defect)",
                      self.refused("implementer", "submit_change", task_id=tid, summary="done"))

    def test_dismiss_defect_on_a_disputed_defect_points_to_rule_dispute(self):
        rid, tid = self.ruling_pending()
        (did,) = self.open_defects(tid)
        self.do("implementer", "dispute_defect", task_id=tid, defect_id=did, reason="out of scope")
        self.assertEqual(self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did, reason="r",
                                      quote="页码从 1 开始"), f"{did} is disputed; rule on it with rule_dispute")
        self.assertEqual(self.s.defects(tid)[-1]["status"], "disputed")

    def test_c1_dispute_everything_then_submit_is_refused(self):
        rid, tid = self.in_review()
        d1, d2 = self.report(tid), self.report(tid, check="C-1")
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        for did in (d1, d2):
            self.do("implementer", "dispute_defect", task_id=tid, defect_id=did, reason="out of scope")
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

    def test_c1_a_dispute_cannot_follow_a_submission(self):
        # Every defect is fixed or closed once submit_change succeeds, so nothing is left to
        # dispute before the change is recorded: an unruled dispute never reaches review.
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="fixed")
        self.assertIn("only an open defect", self.refused("implementer", "dispute_defect", task_id=tid,
                                                          defect_id=did, reason="out of scope"))
        self.do("system", "record_change", task_id=tid, sha="def", author="dsh")
        self.assertFalse(self.s.has_disputes(tid))

    def test_rule_dispute_uphold_reopens_with_ruling_note(self):
        rid, tid, did = self.disputed()
        result = self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold",
                         reason="the requirement asks for an error", quote="参数不合法时要报错")
        self.assertEqual(result["status"], "open")
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["ruling_note"], defect["ruling_quote"]),
                         ("open", "the requirement asks for an error", "参数不合法时要报错"))
        self.assertIn("still open", self.refused("implementer", "submit_change", task_id=tid, summary="x"))

    def test_rule_dispute_dismiss_closes_by_planner_and_unblocks_submit(self):
        rid, tid, did = self.disputed()
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="dismiss", reason="out of scope",
                quote="页码从 1 开始")
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["closed_by"]), ("closed", "planner"))
        self.do("implementer", "submit_change", task_id=tid, summary="unchanged")

    def test_rule_dispute_refuses_a_paraphrase(self):
        rid, tid, did = self.disputed()
        for quote in ["页码从1开始", "参数非法时需要报错", "page numbers start at 1"]:
            with self.subTest(quote=quote):
                msg = self.refused("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="dismiss",
                                   reason="r", quote=quote)
                self.assertIn("not copied exactly", msg)
        self.assertEqual(self.s.defects(tid)[0]["status"], "disputed")

    def test_rule_dispute_refuses_a_too_short_quote(self):
        rid, tid, did = self.disputed()
        self.assertIn("at least 4 characters", self.refused("planner", "rule_dispute", task_id=tid, defect_id=did,
                                                            verdict="dismiss", reason="r", quote=" 分页 "))

    def test_rule_dispute_accepts_quote_with_different_whitespace(self):
        rid = self.submit("页码从 1 开始，\n参数不合法时  要报错。")
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        did = self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.do("implementer", "dispute_defect", task_id=tid, defect_id=did, reason="x")
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold", reason="r",
                quote="开始， 参数不合法时 要报错")

    def test_rule_dispute_refuses_quotes_of_model_written_text(self):
        rid, tid, did = self.disputed()
        for quote in [CHECKS[1], "this is out of scope", "page 0 returns []"]:  # planner check, dispute, defect
            with self.subTest(quote=quote):
                self.assertIn("not copied exactly", self.refused("planner", "rule_dispute", task_id=tid,
                                                                 defect_id=did, verdict="uphold", reason="r",
                                                                 quote=quote))

    def test_rule_dispute_accepts_a_quote_from_a_human_replan_note(self):
        rid = self.submit()
        self.plan(rid)
        self.do("human", "replan", requirement_id=rid, note="错误信息里要带上非法的参数值")
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        did = self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.do("implementer", "dispute_defect", task_id=tid, defect_id=did, reason="x")
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold", reason="the person said so",
                quote="要带上非法的参数值")
        self.assertEqual(self.s.defects(tid)[0]["ruling_quote"], "要带上非法的参数值")

    def test_rule_dispute_accepts_a_quote_from_a_human_check(self):
        rid, tid, did = self.disputed(add=["size 为 0 时也要抛 ValueError"])
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold", reason="human check",
                quote="size 为 0 时也要抛")

    def test_rule_dispute_accepts_a_quote_from_an_edited_check(self):
        rid, tid, did = self.disputed(edit={"C-2": "page 小于 1 时抛 ValueError"})
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold", reason="edited check",
                quote="page 小于 1 时抛")

    def test_rule_dispute_accepts_a_quote_from_an_answer_note(self):
        rid, tid, did = self.disputed()
        asked = self.do("implementer", "escalate", task_id=tid, question="负数页码算不算非法？", options=["算", "不算"])
        self.answer(asked["decision_id"], 0, note="负数和零都算非法页码")
        self.assertEqual(self.s.task(tid)["status"], "rework")
        self.assertIn("not copied exactly", self.refused("planner", "rule_dispute", task_id=tid, defect_id=did,
                                                         verdict="uphold", reason="r", quote="负数页码算不算非法"))
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold", reason="the person said",
                quote="负数和零都算非法")

    def test_rule_dispute_only_on_a_disputed_defect_in_rework(self):
        rid, tid, did = self.to_rework()
        self.assertIn("only a disputed defect", self.refused("planner", "rule_dispute", task_id=tid, defect_id=did,
                                                             verdict="uphold", reason="r", quote="页码从 1 开始"))
        rid2, tid2 = self.in_review()
        d2 = self.report(tid2)
        self.assertIn("`in_review`", self.refused("planner", "rule_dispute", task_id=tid2, defect_id=d2,
                                                  verdict="uphold", reason="r", quote="页码从 1 开始"))

    def test_rule_dispute_needs_reason_and_a_valid_verdict(self):
        rid, tid, did = self.disputed()
        self.assertIn("reason", self.refused("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="uphold",
                                             reason=" ", quote="页码从 1 开始"))
        self.assertIn("`uphold` or `dismiss`", self.refused("planner", "rule_dispute", task_id=tid, defect_id=did,
                                                            verdict="maybe", reason="r", quote="页码从 1 开始"))
        self.assertEqual(self.s.defects(tid)[0]["status"], "disputed")


# ====================================================================================================
# The round cap and the planner's ruling (C4, as refined)
# ====================================================================================================


class RoundCap(StoreCase):
    def test_four_rounds_do_not_need_a_ruling(self):
        rid, tid = self.in_review()
        result = self.rounds(tid, ROUND_LIMIT)
        task = self.s.task(tid)
        self.assertEqual((task["round"], task["ruling"]), (ROUND_LIMIT, 0))
        self.assertNotIn("note", result)
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="round 5 work")

    def test_fifth_request_changes_sets_the_ruling_flag(self):
        rid, tid = self.ruling_pending()
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["round"], task["ruling"], task["ruled"]),
                         ("rework", ROUND_LIMIT + 1, 1, 0))
        self.assertIsNone(self.s.open_decision(rid), "the planner rules before a person is asked")

    def test_submit_change_refused_while_ruling_pending(self):
        rid, tid = self.ruling_pending()
        self.fix_all(tid)
        self.assertIn("planner must rule", self.refused("implementer", "submit_change", task_id=tid, summary="x"))

    def test_get_task_shows_waiting_for_ruling(self):
        rid, tid = self.ruling_pending()
        token = self.session(rid, "planner", "ruling", tid)
        self.assertTrue(self.s.act_session(token, "get_task")["task"]["waiting_for_ruling"])

    def test_dismiss_defect_only_while_ruling(self):
        rid, tid, did = self.to_rework()
        self.assertIn("only while the task waits for a ruling",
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
        self.assertEqual(self.s.task(tid)["ruling"], 1, "dismissing alone does not end the ruling")
        self.assertIn("only an open defect", self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did,
                                                          reason="r", quote="页码从 1 开始"))

    def test_dismiss_defect_refuses_a_fixed_defect(self):
        rid, tid = self.ruling_pending()
        self.fix_all(tid)
        (did,) = [d["id"] for d in self.s.defects(tid) if d["status"] == "fixed"]
        self.assertIn("`fixed`", self.refused("planner", "dismiss_defect", task_id=tid, defect_id=did, reason="r",
                                              quote="页码从 1 开始"))

    def test_extend_rounds_only_while_ruling(self):
        rid, tid, did = self.to_rework()
        self.assertIn("not waiting for a ruling", self.refused("planner", "extend_rounds", task_id=tid, reason="r"))
        self.assertEqual(self.s.task(tid)["round_limit"], ROUND_LIMIT)

    def test_extend_rounds_needs_a_reason(self):
        rid, tid = self.ruling_pending()
        self.assertIn("reason", self.refused("planner", "extend_rounds", task_id=tid, reason=""))
        self.assertEqual(self.s.task(tid)["ruling"], 1)

    def test_extend_rounds_clears_the_ruling_and_grants_two_rounds(self):
        rid, tid = self.ruling_pending()
        result = self.do("planner", "extend_rounds", task_id=tid, reason="the rest can be fixed")
        task = self.s.task(tid)
        self.assertEqual((task["ruling"], task["ruled"], task["round_limit"]), (0, 1, ROUND_LIMIT + 1 + EXTRA_ROUNDS))
        self.assertEqual(result["round_limit"], task["round_limit"])
        self.fix_all(tid)
        self.submit_and_record(tid, "r5")
        # two more request_changes stay within the new limit
        for _ in range(EXTRA_ROUNDS):
            result = self.review_round(tid)
            self.assertNotIn("escalated", result)
            self.assertIsNone(self.s.open_decision(rid))
            self.fix_all(tid)
            self.submit_and_record(tid, f"r{self.s.task(tid)['round']}")
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_exceeding_again_after_extend_asks_a_person_directly(self):
        rid, tid = self.ruling_pending()
        self.do("planner", "extend_rounds", task_id=tid, reason="more")
        self.fix_all(tid)
        self.submit_and_record(tid, "r5")
        result = self.rounds(tid, EXTRA_ROUNDS + 1)
        self.assertIn("escalated", result)
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"], task["ruling"]), ("escalated", "rework", 0))
        d = self.decision(rid)
        self.assertEqual((d["id"], d["task_id"], d["raised_by"]), (result["escalated"], tid, "system"))
        self.assertEqual(self.effects(d["id"]), ["extend", "accept", "abort"])
        self.assertEqual(d["options"][-1], ABORT_OPTION)

    def test_planner_escalate_during_ruling_ends_the_ruling(self):
        rid, tid = self.ruling_pending()
        token = self.session(rid, "planner", "ruling", tid)
        asked = self.s.act_session(token, "escalate", question="验收者一直在提新问题，要继续吗？",
                                   options=["继续", "按现状交付"])
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"], task["ruling"], task["ruled"]),
                         ("escalated", "rework", 0, 1))
        self.assertEqual(task["round_limit"], ROUND_LIMIT, "handing the ruling to a person grants no rounds by itself")
        self.assertIn("your options were not used", asked["note"], "the planner is told its options were replaced")
        d = self.decision(rid)
        self.assertEqual((d["id"], d["raised_by"]), (asked["decision_id"], "agy"))
        # The choices of a round ruling are fixed: a planner's own option could only resume, which would
        # look like a choice while doing nothing.
        self.assertEqual(d["options"], ["再给两轮", "按现状交付，剩下的问题先不管", ABORT_OPTION])
        self.assertEqual(self.effects(d["id"]), ["extend", "accept", "abort"])
        self.answer(d["id"], 0, note="继续，但别再加新要求")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["ruling"]), ("rework", 0))
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="after the person's answer")

    def test_exceeding_again_after_planner_escalate_asks_a_person_directly(self):
        rid, tid = self.ruling_pending()
        asked = self.do("planner", "escalate", task_id=tid, question="继续吗？", options=["继续", "停"])
        self.answer(asked["decision_id"], 0)  # the person grants two more rounds
        for n in range(EXTRA_ROUNDS + 1):  # the two granted rounds, then the one that exceeds them
            self.fix_all(tid)
            self.submit_and_record(tid, f"r5-{n}")
            result = self.rounds(tid, 1)
            if "escalated" in result:
                break
        self.assertEqual(self.s.task(tid)["round"], self.s.task(tid)["round_limit"] + 1, "it went past the new limit")
        self.assertIn("escalated", result)
        self.assertEqual(result["status"], "escalated")
        self.assertIn("end your session", result["note"])
        self.assertEqual(self.s.task(tid)["ruling"], 0)
        self.assertEqual(self.effects(result["escalated"]), ["extend", "accept", "abort"])

    def test_planner_escalate_during_ruling_person_extends(self):
        rid, tid = self.ruling_pending()
        asked = self.do("planner", "escalate", task_id=tid, question="继续吗？", options=["继续", "停"])
        self.choose(rid, "extend")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["ruling"], task["ruled"], task["round_limit"]),
                         ("rework", 0, 1, task["round"] + EXTRA_ROUNDS))
        self.fix_all(tid)
        self.submit_and_record(tid, "r5")
        result = self.review_round(tid)
        self.assertNotIn("escalated", result)
        self.assertIsNone(self.s.open_decision(rid), asked["decision_id"] + " was the only question")

    def test_planner_escalate_during_ruling_person_accepts(self):
        rid, tid = self.ruling_pending()
        self.do("planner", "escalate", task_id=tid, question="继续吗？", options=["继续", "停"])
        self.choose(rid, "accept")
        self.assertEqual(self.s.task(tid)["status"], "accepted")
        self.assertEqual(self.open_defects(tid), [])
        self.do("system", "merge", task_id=tid)

    def test_implementer_escalate_during_ruling_does_not_end_it(self):
        rid, tid = self.ruling_pending()
        asked = self.do("implementer", "escalate", task_id=tid, question="可以先合并吗？", options=["可以", "不可以"])
        self.assertEqual(self.s.task(tid)["ruling"], 1)
        self.answer(asked["decision_id"], 0)
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["ruling"]), ("rework", 1))
        self.fix_all(tid)
        self.assertIn("planner must rule", self.refused("implementer", "submit_change", task_id=tid, summary="x"))

    def test_rule_dispute_still_works_during_ruling(self):
        rid, tid = self.ruling_pending()
        (did,) = self.open_defects(tid)
        self.do("implementer", "dispute_defect", task_id=tid, defect_id=did, reason="out of scope")
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="dismiss", reason="r",
                quote="页码从 1 开始")
        self.assertEqual(self.s.task(tid)["ruling"], 1)


# ====================================================================================================
# Decisions: effects, abort, requirement-level questions (6.3, C5)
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
        self.assertIn("escalated", result)
        return rid, tid, did

    def round_cap_decision(self) -> tuple[str, str]:
        rid, tid = self.ruling_pending()
        self.do("planner", "extend_rounds", task_id=tid, reason="more")
        self.fix_all(tid)
        self.submit_and_record(tid, "r5")
        self.rounds(tid, EXTRA_ROUNDS + 1)
        self.decision(rid)
        return rid, tid

    # --- MAX_FAILED_FIXES -------------------------------------------------------------------------

    def test_one_failed_fix_does_not_escalate(self):
        rid, tid, did = self.to_rework()
        self.fix_all(tid)
        self.submit_and_record(tid)
        self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=False, note="no")
        self.assertIsNone(self.s.open_decision(rid))

    def test_max_failed_fixes_escalates_the_task(self):
        rid, tid, did = self.failed_twice()
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("escalated", "in_review"))
        d = self.decision(rid)
        self.assertEqual((d["task_id"], d["raised_by"]), (tid, "system"))  # raised by the rule, not the reviewer
        self.assertIn(did, d["detail"])  # the id is for the person's details; the question names the requirement
        self.assertIn(f"still [] #{MAX_FAILED_FIXES - 1}", d["detail"])
        self.assertEqual(self.effects(d["id"]), [f"retry:{did}", f"waive:{did}", "abort"])
        self.assertEqual(d["options"].count(ABORT_OPTION), 1)
        self.assertEqual(self.s.defects(tid)[0]["failed_fixes"], MAX_FAILED_FIXES)

    def test_escalated_task_refuses_work(self):
        rid, tid, did = self.failed_twice()
        self.assertIn("`escalated`", self.refused("reviewer", "finish_review", task_id=tid,
                                                  verdict="request_changes"))
        self.assertIn("`escalated`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))
        self.assertIn("`escalated`", self.refused("system", "merge", task_id=tid))

    def test_retry_effect_resets_failures_and_returns_to_rework(self):
        rid, tid, did = self.failed_twice()
        result = self.choose(rid, "retry", note="再试一次，注意 page=0")
        self.assertEqual(result["task_status"], "rework")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("rework", None))
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["failed_fixes"]), ("open", 0))
        self.do("implementer", "mark_fixed", task_id=tid, defect_id=did, note="third try")

    def test_waive_effect_closes_the_defect_and_resumes(self):
        rid, tid, did = self.failed_twice()
        result = self.choose(rid, "waive")
        self.assertEqual(result["task_status"], "in_review")
        defect = self.s.defects(tid)[0]
        self.assertEqual((defect["status"], defect["closed_by"]), ("closed", "human"))
        self.assertIn("waived", defect["verify_note"])
        self.assertEqual(self.do("reviewer", "finish_review", task_id=tid, verdict="approve")["status"], "accepted")

    def test_resume_effect_returns_to_the_status_before_escalation(self):
        rid, tid = self.in_review()
        asked = self.do("reviewer", "escalate", task_id=tid, question="检查项没覆盖性能，怎么办？", options=["忽略", "加检查项"])
        self.assertEqual(self.s.task(tid)["status"], "escalated")
        result = self.answer(asked["decision_id"], 1, note="加上", new_check="10 万条数据时 1 秒内返回")
        self.assertEqual(result["task_status"], "in_review")
        added = next(c for c in self.s.checks(tid) if c["id"] == result["new_check"])
        self.assertEqual((added["text"], added["source"]), ("10 万条数据时 1 秒内返回", "human"))
        self.report(tid, check=added["id"])  # a person's new check can be cited

    def test_extend_effect_grants_two_rounds_from_now(self):
        rid, tid = self.round_cap_decision()
        rnd = self.s.task(tid)["round"]
        result = self.choose(rid, "extend")
        task = self.s.task(tid)
        self.assertEqual((result["task_status"], task["status"], task["round_limit"]), ("rework", "rework",
                                                                                         rnd + EXTRA_ROUNDS))
        self.fix_all(tid)
        self.submit_and_record(tid, "after-extend")
        result = self.rounds(tid, EXTRA_ROUNDS + 1)
        self.assertIn("escalated", result, "exceeding again asks a person again")
        self.assertEqual(self.effects(result["escalated"]), ["extend", "accept", "abort"])

    def test_accept_effect_closes_open_defects_and_accepts(self):
        rid, tid = self.round_cap_decision()
        result = self.choose(rid, "accept")
        self.assertEqual(result["task_status"], "accepted")
        self.assertEqual({(d["status"], d["closed_by"]) for d in self.s.defects(tid) if d["closed_by"] == "human"},
                         {("closed", "human")})
        self.assertFalse([d for d in self.s.defects(tid) if d["status"] in ("open", "disputed")])
        self.assertEqual(self.do("system", "merge", task_id=tid)["status"], "merged")

    def test_abort_effect_cascades_to_requirement_and_tasks(self):
        rid, tid = self.round_cap_decision()
        result = self.choose(rid, "abort")
        self.assertEqual(result["requirement_status"], "aborted")
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("aborted", None))
        self.assertIsNone(self.s.open_decision(rid))
        self.assertIn("finished", self.refused("implementer", "escalate", task_id=tid, question="q", options=["a", "b"]))
        self.assertIn("`aborted`", self.refused("implementer", "submit_change", task_id=tid, summary="x"))
        self.assertIn("`aborted`", self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s",
                                                files=["a.py"], checks=CHECKS))

    def test_abort_keeps_voided_tasks_void(self):
        rid = self.submit()
        old = self.plan(rid)
        self.do("human", "replan", requirement_id=rid, note="重做")
        asked = self.do("planner", "escalate", requirement_id=rid, question="还要做吗？", options=["做", "不做"])
        self.answer(asked["decision_id"], 2)
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")
        self.assertEqual(self.s.task(old)["status"], "void")

    def test_abort_from_failed_fixes(self):
        rid, tid, did = self.failed_twice()
        self.choose(rid, "abort")
        self.assertEqual((self.s.requirement(rid)["status"], self.s.task(tid)["status"]), ("aborted", "aborted"))

    def test_every_decision_gets_an_abort_option(self):
        made = []
        rid = self.submit()
        made.append(self.do("planner", "escalate", requirement_id=rid, question="q", options=["a", "b"])["decision_id"])
        self.answer(made[-1], 0)
        rid, tid = self.in_review()
        made.append(self.do("reviewer", "escalate", task_id=tid, question="q", options=["a", "b"])["decision_id"])
        self.answer(made[-1], 0)
        made.append(self.do("system", "escalate", task_id=tid, question="merge failed",
                            options=["retry", "give up"])["decision_id"])
        self.answer(made[-1], 0)
        rid2, tid2, _ = self.failed_twice()
        made.append(self.s.open_decision(rid2)["id"])
        rid3, tid3 = self.round_cap_decision()
        made.append(self.s.open_decision(rid3)["id"])
        for did in made:
            row = next(d for d in self.s.decisions() if d["id"] == did)
            options, effects = json.loads(row["options"]), json.loads(row["effects"])
            with self.subTest(decision=did):
                self.assertEqual(len(options), len(effects))
                self.assertEqual(effects.count("abort"), 1)
                self.assertEqual(options[effects.index("abort")], ABORT_OPTION)

    def test_an_option_worded_as_abort_always_aborts(self):
        # 6.3: the system adds the abort option so a person can always stop. An agent that offers
        # an option with the same words must not leave a "终止这个需求" that only resumes.
        rid, tid = self.in_review()
        asked = self.do("reviewer", "escalate", task_id=tid, question="q",
                        options=["继续", ABORT_OPTION, "换个做法", f"  {ABORT_OPTION} "])
        row = next(d for d in self.s.decisions() if d["id"] == asked["decision_id"])
        options, effects = json.loads(row["options"]), json.loads(row["effects"])
        self.assertEqual(options, ["继续", "换个做法", ABORT_OPTION], "the agent's copies are dropped")
        self.assertEqual(effects, ["resume", "resume", "abort"])

    def test_an_abort_option_does_not_count_towards_two(self):
        rid, tid = self.in_review()
        self.assertIn("at least two options", self.refused("reviewer", "escalate", task_id=tid, question="q",
                                                           options=["继续", ABORT_OPTION]))
        self.assertEqual(self.s.task(tid)["status"], "in_review")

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
        for role in ("planner", "implementer", "reviewer"):
            with self.subTest(role=role):
                self.assertIn("at least two options", self.refused(role, "escalate", task_id=tid, question="q",
                                                                   options=["only one"]))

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
        rid, tid = self.in_review()
        asked = self.do("reviewer", "escalate", task_id=tid, question="q", options=["a", "b"])
        self.answer(asked["decision_id"], 0)
        self.assertIn("already answered", self.refused("human", "answer_decision", decision_id=asked["decision_id"],
                                                       choice=1))
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_answer_validates_the_choice_and_the_decision(self):
        rid, tid = self.in_review()
        asked = self.do("reviewer", "escalate", task_id=tid, question="q", options=["a", "b"])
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
        rid, tid = self.in_review()
        asked = self.do("reviewer", "escalate", task_id=tid, question="用哪种异常？", options=["ValueError", "TypeError"])
        note = "  用 ValueError，\n消息写中文  "
        self.answer(asked["decision_id"], 0, note=note)
        row = next(d for d in self.s.decisions(rid) if d["id"] == asked["decision_id"])
        self.assertEqual((row["status"], row["choice"], row["note"]), ("answered", "ValueError", note))
        token = self.session(rid, "reviewer", "review", tid)
        answers = self.s.act_session(token, "get_task")["human_answers"]
        self.assertEqual([(a["question"], a["choice"], a["note"]) for a in answers], [("用哪种异常？", "ValueError", note)])

    def test_escalate_needs_a_question_and_two_options(self):
        rid, tid = self.in_review()
        self.assertIn("write the question", self.refused("reviewer", "escalate", task_id=tid, question=" ",
                                                         options=["a", "b"]))
        self.assertIn("at least two options", self.refused("reviewer", "escalate", task_id=tid, question="q",
                                                           options=["a", "  ", ""]))
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_only_one_open_decision_per_requirement(self):
        rid, tid = self.in_review()
        self.do("reviewer", "escalate", task_id=tid, question="q", options=["a", "b"])
        self.assertIn("already waiting for a person", self.refused("planner", "escalate", requirement_id=rid,
                                                                   question="q2", options=["a", "b"]))

    def test_escalate_refused_on_a_finished_task_or_requirement(self):
        rid = self.submit()
        void = self.plan(rid)
        self.do("human", "replan", requirement_id=rid, note="换个做法")
        self.assertIn("`void`", self.refused("planner", "escalate", task_id=void, question="q", options=["a", "b"]))
        self.assertIsNone(self.s.open_decision(rid))
        rid, tid = self.merged()
        self.do("planner", "write_report", requirement_id=rid, text="done")
        self.assertIn("finished", self.refused("planner", "escalate", requirement_id=rid, question="q",
                                               options=["a", "b"]))

    # --- requirement-level decisions (C5) -----------------------------------------------------

    def test_planner_asks_before_creating_a_task(self):
        rid = self.submit()
        token = self.session(rid, "planner", "plan")
        asked = self.s.act_session(token, "escalate", question="非法参数时抛 ValueError 还是 TypeError？",
                                   options=["ValueError", "TypeError"])
        d = self.decision(rid)
        self.assertEqual((d["id"], d["task_id"], d["requirement_id"]), (asked["decision_id"], None, rid))
        self.assertEqual(self.effects(d["id"]), ["resume", "resume", "abort"])
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        self.assertIn("still open", self.refused_session(token, "create_task", title="t", spec="s", files=["a.py"],
                                                         checks=CHECKS))
        self.assertIsNone(self.s.current_task(rid))

    def test_requirement_level_answer_lets_the_planner_create_its_task(self):
        rid = self.submit()
        asked = self.do("planner", "escalate", requirement_id=rid, question="用哪种异常？",
                        options=["ValueError", "TypeError"])
        result = self.answer(asked["decision_id"], 0, note="ValueError，消息写清楚")
        self.assertNotIn("task_status", result)
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        token = self.session(rid, "planner", "plan")
        seen = self.s.act_session(token, "get_requirement")
        self.assertEqual([(a["choice"], a["note"], a["task_id"]) for a in seen["human_answers"]],
                         [("ValueError", "ValueError，消息写清楚", None)])
        self.assertIsNone(seen["open_question"])
        self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")

    def test_get_requirement_shows_the_open_question(self):
        rid = self.submit()
        asked = self.do("planner", "escalate", requirement_id=rid, question="用哪种异常？", options=["a", "b"])
        seen = self.do("planner", "get_requirement", requirement_id=rid)
        self.assertEqual(seen["open_question"], {"decision_id": asked["decision_id"], "question": "用哪种异常？"})

    def test_new_check_refused_on_a_requirement_level_answer(self):
        rid = self.submit()
        asked = self.do("planner", "escalate", requirement_id=rid, question="q", options=["a", "b"])
        msg = self.refused("human", "answer_decision", decision_id=asked["decision_id"], choice=0,
                           new_check="一条检查项")
        self.assertIn("about the requirement, not a task", msg)
        self.assertEqual(self.s.open_decision(rid)["id"], asked["decision_id"], "the refused answer changed nothing")
        self.assertEqual(self.s._all("SELECT * FROM checks"), [])

    def test_requirement_level_abort_from_draft(self):
        rid = self.submit()
        asked = self.do("planner", "escalate", requirement_id=rid, question="q", options=["a", "b"])
        self.answer(asked["decision_id"], 2)
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")

    def test_requirement_level_answer_note_is_quotable(self):
        rid = self.submit()
        asked = self.do("planner", "escalate", requirement_id=rid, question="q", options=["a", "b"])
        self.answer(asked["decision_id"], 0, note="空列表时返回空列表即可")
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.submit_and_record(tid)
        did = self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.do("implementer", "dispute_defect", task_id=tid, defect_id=did, reason="x")
        self.do("planner", "rule_dispute", task_id=tid, defect_id=did, verdict="dismiss", reason="r",
                quote="返回空列表即可")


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
        self.do("human", "replan", requirement_id=rid, note="重做")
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

    def test_max_stalls_raises_a_decision(self):
        rid, tid = self.in_review()
        for i in range(MAX_STALLS):
            token = self.session(rid, "reviewer", "review", tid)
            ended = self.do("system", "end_session", requirement_id=rid, token=token, ok=True,
                            final_text=f"I looked around #{i}")
            self.assertEqual((ended["progressed"], ended["stalls"]), (False, i + 1))
        self.assertIn("escalated", ended)
        d = self.decision(rid)
        self.assertEqual((d["task_id"], d["raised_by"]), (tid, "system"))
        self.assertNotIn("I looked around", d["question"], "an agent's words never reach a question")
        last = self.s.sessions(rid)[-1]
        self.assertEqual(d["question"], f"连续 {MAX_STALLS} 次尝试都没有任何进展，可能卡住了。要再试一次吗？")
        self.assertEqual(d["detail"], f"最后一次：codex / review，会话 #{last['n']}")
        self.assertEqual(self.effects(d["id"]), ["resume", "abort"])
        self.assertEqual(self.s.task(tid)["status"], "escalated")
        self.choose(rid, "resume")
        self.assertEqual(self.s.task(tid)["status"], "in_review")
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
        self.assertIn("escalated", ended)
        self.assertEqual(self.s.task(tid)["resume_status"], "in_review")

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
        self.assertIn("escalated", ended)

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
        self.assertEqual(self.refused("reviewer", "escalate", task_id=tid, question="q", options="ab"),
                         "`options` must be a list of strings, got str")
        self.assertIn("`question` must be a string", self.refused("reviewer", "escalate", task_id=tid,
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
        self.assertIn("must be", self.refused("human", "approve_plan", requirement_id=rid, edit=["C-1"]))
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
        self.assertEqual(events, [("person", "human", "submit_requirement", 1), ("agy", "planner", "create_task", 0),
                                  ("agy", "planner", "create_task", 1)])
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
        self.refused("human", "approve_plan", requirement_id=rid, drop=["C-1"], add=["x"], edit={"C-2": " "})
        self.assertEqual([(c["status"], c["source"]) for c in self.s.checks("T-1", active_only=False)],
                         [("active", "planner"), ("active", "planner")])

    def test_state_survives_reopening_the_store(self):
        rid, tid = self.ruling_pending()
        token = self.session(rid, "planner", "ruling", tid)
        events = len(self.s.events())
        self.reopen()
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["round"], task["ruling"]), ("rework", ROUND_LIMIT + 1, 1))
        self.assertEqual(len(self.s.events()), events)
        self.fix_all(tid)
        self.assertIn("planner must rule", self.refused("implementer", "submit_change", task_id=tid, summary="x"))
        self.s.act_session(token, "extend_rounds", reason="survived a restart")
        self.reopen()
        self.assertEqual(self.s.task(tid)["ruled"], 1)
        self.do("implementer", "submit_change", task_id=tid, summary="after restart")
        self.reopen()
        self.assertTrue(self.s.task(tid)["pending_submission"], "a submission survives a crash before commit")
        self.do("system", "record_change", task_id=tid, sha="r5", author="dsh")
        self.assertEqual(self.s.task(tid)["status"], "in_review")

    def test_open_decision_survives_reopening_and_can_be_answered(self):
        rid, tid = self.in_review()
        asked = self.do("reviewer", "escalate", task_id=tid, question="q", options=["a", "b"])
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
        self.assertIn("escalated", ended)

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
