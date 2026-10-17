"""The rules hold whatever an agent tries. No model is involved in these tests."""

import os
import tempfile
import unittest

from onto.store import MAX_REWORK, RuleError, Store

CHECKS = ["returns the requested page", "rejects page < 1 with ValueError"]


class Rules(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.s = Store(os.path.join(self.dir.name, "onto.db"))
        self.s.act("agy", "planner", "create_task", title="pager", spec="write paginate()",
                   files=["pager.py"], checks=CHECKS)

    def tearDown(self):
        self.s.db.close()
        self.dir.cleanup()

    def to_review(self):
        """Take T-1 from todo to in_review with one change."""
        self.s.act("scheduler", "system", "start_work", task_id="T-1")
        self.s.act("dsh", "implementer", "submit_change", task_id="T-1", summary="first version")
        self.s.act("scheduler", "system", "record_change", task_id="T-1", sha="abc123", author="dsh")

    def refused(self, actor, role, action, **args) -> str:
        with self.assertRaises(RuleError) as caught:
            self.s.act(actor, role, action, **args)
        return str(caught.exception)

    def test_task_needs_files_and_checks(self):
        self.assertIn("at least two", self.refused("agy", "planner", "create_task", title="t", spec="s",
                                                   files=["a.py"], checks=["only one"]))
        self.assertIn("files", self.refused("agy", "planner", "create_task", title="t", spec="s",
                                            files=[], checks=CHECKS))

    def test_roles_are_enforced(self):
        self.to_review()
        self.assertIn("may not", self.refused("dsh", "implementer", "report_defect", task_id="T-1",
                                              check_id="C-1", file="pager.py", summary="x"))
        self.assertIn("may not", self.refused("codex", "reviewer", "submit_change", task_id="T-1", summary="x"))
        self.assertIn("may not", self.refused("codex", "reviewer", "merge", task_id="T-1"))

    def test_cannot_merge_before_accepted(self):
        self.to_review()
        self.assertIn("only an accepted task", self.refused("scheduler", "system", "merge", task_id="T-1"))

    def test_defect_must_cite_a_check_and_an_owned_file(self):
        self.to_review()
        self.assertIn("not an acceptance check", self.refused(
            "codex", "reviewer", "report_defect", task_id="T-1", check_id="C-99", file="pager.py", summary="x"))
        self.assertIn("not one of this task's files", self.refused(
            "codex", "reviewer", "report_defect", task_id="T-1", check_id="C-1", file="other.py", summary="x"))

    def test_cannot_approve_with_open_defect(self):
        self.to_review()
        self.s.act("codex", "reviewer", "report_defect", task_id="T-1", check_id="C-2", file="pager.py", summary="no check")
        self.assertIn("cannot approve", self.refused("codex", "reviewer", "finish_review", task_id="T-1", verdict="approve"))

    def test_cannot_resubmit_with_open_defect(self):
        self.to_review()
        self.s.act("codex", "reviewer", "report_defect", task_id="T-1", check_id="C-2", file="pager.py", summary="no check")
        self.s.act("codex", "reviewer", "finish_review", task_id="T-1", verdict="request_changes")
        self.assertIn("still open", self.refused("dsh", "implementer", "submit_change", task_id="T-1", summary="again"))

    def test_fix_must_be_verified_before_review_ends(self):
        self.to_review()
        self.s.act("codex", "reviewer", "report_defect", task_id="T-1", check_id="C-2", file="pager.py", summary="no check")
        self.s.act("codex", "reviewer", "finish_review", task_id="T-1", verdict="request_changes")
        self.s.act("dsh", "implementer", "mark_fixed", task_id="T-1", defect_id="D-1", note="added the check")
        self.s.act("dsh", "implementer", "submit_change", task_id="T-1", summary="fix")
        self.s.act("scheduler", "system", "record_change", task_id="T-1", sha="def456", author="dsh")
        self.assertIn("verify these fixes first", self.refused(
            "codex", "reviewer", "finish_review", task_id="T-1", verdict="approve"))

    def test_rework_loop_to_merge(self):
        self.test_fix_must_be_verified_before_review_ends()
        self.s.act("codex", "reviewer", "verify_fix", task_id="T-1", defect_id="D-1", passed=True, note="raises now")
        self.s.act("codex", "reviewer", "finish_review", task_id="T-1", verdict="approve")
        self.assertEqual(self.s.act("scheduler", "system", "merge", task_id="T-1"), {"status": "merged"})

    def test_repeated_failed_fix_goes_to_a_human(self):
        self.to_review()
        self.s.act("codex", "reviewer", "report_defect", task_id="T-1", check_id="C-2", file="pager.py", summary="no check")
        for attempt in range(MAX_REWORK):
            self.s.act("codex", "reviewer", "finish_review", task_id="T-1", verdict="request_changes")
            self.s.act("dsh", "implementer", "mark_fixed", task_id="T-1", defect_id="D-1", note="tried")
            self.s.act("dsh", "implementer", "submit_change", task_id="T-1", summary="fix attempt")
            self.s.act("scheduler", "system", "record_change", task_id="T-1", sha=f"sha{attempt}", author="dsh")
            result = self.s.act("codex", "reviewer", "verify_fix", task_id="T-1", defect_id="D-1",
                                passed=False, note="still accepts page 0")
        self.assertEqual(result["escalated"], "Q-1")
        self.assertEqual(self.s.status("T-1"), "escalated")
        self.assertEqual(len(self.s.decisions()), 1)

    # --- stopping for a human and going on afterwards ----------------------------------------

    def test_answer_puts_the_task_back_where_it_stopped(self):
        self.to_review()
        self.s.act("codex", "reviewer", "escalate", task_id="T-1", question="Is page 0 the first page?",
                   options=["no, pages start at 1", "yes"])
        self.assertEqual(self.s.status("T-1"), "escalated")
        self.assertIn("is `escalated`", self.refused("codex", "reviewer", "finish_review", task_id="T-1", verdict="approve"))
        result = self.s.act("human", "human", "answer_decision", decision_id="Q-1", choice=0, note="页码从 1 开始，别改")
        self.assertEqual(result["task_status"], "in_review")
        answers = self.s.act("codex", "reviewer", "get_task", task_id="T-1")["human_answers"]
        self.assertEqual(answers, [{"decision_id": "Q-1", "question": "Is page 0 the first page?",
                                    "choice": "no, pages start at 1", "note": "页码从 1 开始，别改"}])

    def test_only_a_human_answers_and_only_once(self):
        self.to_review()
        self.s.act("dsh", "implementer", "escalate", task_id="T-1", question="q", options=["a", "b"])
        for actor, role in (("agy", "planner"), ("dsh", "implementer"), ("codex", "reviewer"), ("scheduler", "system")):
            self.assertIn("may not", self.refused(actor, role, "answer_decision", decision_id="Q-1", choice=0))
        self.s.act("human", "human", "answer_decision", decision_id="Q-1", choice=1)
        self.assertIn("already answered", self.refused("human", "human", "answer_decision", decision_id="Q-1", choice=0))

    def test_a_check_written_by_the_human_can_be_cited(self):
        self.to_review()
        self.s.act("dsh", "implementer", "escalate", task_id="T-1", question="q", options=["a", "b"])
        added = self.s.act("human", "human", "answer_decision", decision_id="Q-1", choice=0,
                           new_check="错误信息必须包含 PAGER-E42")["new_check"]
        checks = self.s.act("codex", "reviewer", "get_task", task_id="T-1")["acceptance_checks"]
        self.assertEqual(checks[-1], {"id": added, "text": "错误信息必须包含 PAGER-E42", "source": "human"})
        self.s.act("codex", "reviewer", "report_defect", task_id="T-1", check_id=added, file="pager.py", summary="no code")

    def test_one_more_round_after_the_cap(self):
        self.test_repeated_failed_fix_goes_to_a_human()
        result = self.s.act("human", "human", "answer_decision", decision_id="Q-1", choice=0)
        self.assertEqual(result["task_status"], "rework")
        self.s.act("dsh", "implementer", "mark_fixed", task_id="T-1", defect_id="D-1", note="third try")

    def test_waiving_a_defect_lets_the_review_finish(self):
        self.test_repeated_failed_fix_goes_to_a_human()
        self.s.act("human", "human", "answer_decision", decision_id="Q-1", choice=1, note="这个不重要，放行")
        self.s.act("codex", "reviewer", "finish_review", task_id="T-1", verdict="approve")
        self.assertEqual(self.s.status("T-1"), "accepted")

    def test_state_survives_reopening_the_store(self):
        self.to_review()
        self.s.act("codex", "reviewer", "report_defect", task_id="T-1", check_id="C-2", file="pager.py", summary="no check")
        path = self.s.db.execute("PRAGMA database_list").fetchone()["file"]
        self.s.db.close()
        self.s = Store(path)  # as a new scheduler process would
        self.assertEqual(self.s.status("T-1"), "in_review")
        self.s.act("codex", "reviewer", "finish_review", task_id="T-1", verdict="request_changes")
        self.assertEqual(self.s.status("T-1"), "rework")

    def test_refusals_are_logged(self):
        self.to_review()
        self.refused("scheduler", "system", "merge", task_id="T-1")
        last = self.s.events()[-1]
        self.assertEqual((last["action"], last["ok"]), ("merge", 0))


if __name__ == "__main__":
    unittest.main()
