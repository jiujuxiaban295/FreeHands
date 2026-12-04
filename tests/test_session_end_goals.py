"""When a session is over (design 8.3): its goal, read from the store, not the end of a reply.

Two halves:

  * Scheduler.goal(rid, tid, purpose) for every purpose, against real store states built with
    Store actions (no harness, no git);
  * end to end through the command line with the fake harness: an implementer that waits for its
    own background job and is nudged in the same session, one that never submits (exactly
    `nudges` resumes, then the stall rules), one that keeps working after it submitted (not cut
    off), and background work that shows no sign of life or outlives a hard timeout (killed with it).

Run:  python3 -m unittest tests.test_session_end_goals -v
"""

from __future__ import annotations

import glob
import json
import os
import signal
import subprocess
import sys
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from freehands import prompts  # noqa: E402
from freehands.scheduler import Paths, Scheduler  # noqa: E402
from freehands.store import MAX_STALLS, RuleError  # noqa: E402
from tests import scenarios  # noqa: E402
from tests.test_flow import FlowCase  # noqa: E402
from tests.test_rules import REQ, StoreCase  # noqa: E402

ME = "tests.test_session_end_goals"
PURPOSES = ("plan", "ruling", "report", "implement", "review")


# --- the goal, against the store ----------------------------------------------------------------

class GoalCase(StoreCase):
    """A store from tests/test_rules.py, plus the scheduler's goal for it."""

    def setUp(self):
        super().setUp()
        self.paths = Paths(self.tmp)
        self.paths.db = self.path  # the scheduler's goal opens its own connection on this file
        self.sched = Scheduler(self.s, self.paths, out=open(os.devnull, "w"))
        self.addCleanup(self.sched.out.close)

    def goal(self, rid: str, tid: str | None, purpose: str):
        reached = self.sched.goal(rid, tid, purpose)
        for cell in reached.__closure__ or ():  # close the goal's own store connection afterwards
            if hasattr(cell.cell_contents, "close") and hasattr(cell.cell_contents, "act"):
                self.addCleanup(cell.cell_contents.close)
        return reached

    def escalate(self, rid: str, tid: str | None = None) -> str:
        return self.do("system", "escalate", requirement_id=rid, task_id=tid, question="要继续吗？",
                       options=["继续"])["decision_id"]

    def two_defects_in_rework(self) -> tuple[str, str, str, str]:
        rid, tid = self.in_review()
        d1 = self.report(tid, summary="page 0 returns []")
        d2 = self.report(tid, summary="size 0 returns []")
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.assertEqual(self.s.task(tid)["status"], "rework")
        return rid, tid, d1, d2


class PlanGoal(GoalCase):
    def test_draft_is_not_reached(self):
        rid = self.submit()
        self.assertFalse(self.goal(rid, None, "plan")())

    def test_reached_by_create_task(self):
        rid = self.submit()
        reached = self.goal(rid, None, "plan")
        self.plan(rid)
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")
        self.assertTrue(reached())

    def test_reached_by_the_planner_asking(self):
        # Design 5.13: before the plan the planner asks in the conversation; the person is next.
        rid = self.submit()
        reached = self.goal(rid, None, "plan")
        self.do("planner", "reply", requirement_id=rid, kind="ask", text="非法参数抛哪种异常？")
        self.assertEqual(self.s.requirement(rid)["status"], "talking")
        self.assertTrue(reached())

    def test_reached_by_a_question_of_the_systems_on_the_requirement(self):
        rid = self.submit()
        reached = self.goal(rid, None, "plan")
        self.do("system", "escalate", requirement_id=rid, question="git 出了问题", options=["重试"])
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        self.assertTrue(reached())

    def test_answered_question_on_a_draft_is_no_longer_reached(self):
        rid = self.submit()
        reached = self.goal(rid, None, "plan")
        did = self.do("system", "escalate", requirement_id=rid, question="git 出了问题", options=["重试"])["decision_id"]
        self.do("human", "answer_decision", decision_id=did, choice=0)
        self.assertFalse(reached(), "a fresh plan session after the answer has work to do again")

    def test_a_plan_the_person_did_not_agree_with_is_draft_again(self):
        rid = self.submit()
        self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="分页从 0 开始")
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        self.assertFalse(self.goal(rid, None, "plan")())
        self.assertFalse(self.goal(rid, None, "converse")())

    def test_a_scan_under_way_goes_on_when_the_person_speaks(self):
        # Design 5.14: their words wait; the scan's session ends with its report, and only then is it the planner's turn.
        rid = self.submit(settled=False)
        self.do("planner", "reply", requirement_id=rid, kind="settled", reading="1-based pages")
        self.do("system", "begin_scan", requirement_id=rid)
        scanning, conversing = self.goal(rid, None, "scan"), self.goal(rid, None, "converse")
        self.do("human", "say", requirement_id=rid, text="每页最多 100 条")
        self.assertFalse(scanning(), "the person spoke: the scan goes on")
        self.assertFalse(conversing(), "the planner has not replied to their words")
        self.do("reviewer", "report_scan", requirement_id=rid, asked="P1", code="pager.py: nothing there yet")
        self.assertTrue(scanning(), "the report is in")
        self.assertFalse(conversing())

    def test_a_turn_of_the_conversation_ends_when_the_planner_replied(self):
        # Design 5.13: one session of purpose `converse` is one turn of the planner's.
        rid = self.submit(settled=False)
        reached = self.goal(rid, None, "converse")
        self.assertFalse(reached())
        self.do("planner", "reply", requirement_id=rid, kind="ask", text="页码从 0 还是 1 开始？")
        self.assertTrue(reached(), "it asked: the person is next")
        self.do("human", "say", requirement_id=rid, text="从 1 开始")
        self.assertFalse(reached(), "the person answered: the planner's turn again")
        self.do("planner", "get_requirement", requirement_id=rid)
        self.do("planner", "reply", requirement_id=rid, kind="settled", reading="1-based pages")
        self.assertTrue(reached(), "it said the direction is settled: the plan is next")
        # Design 5.14: the scan comes first. A plan session has nothing to do until it is in, and ends at once.
        self.assertTrue(self.goal(rid, None, "plan")(), "no scan yet: a plan session cannot plan")
        scanning = self.goal(rid, None, "scan")
        self.do("system", "begin_scan", requirement_id=rid)
        self.assertFalse(scanning(), "the scan is under way")
        self.do("reviewer", "report_scan", requirement_id=rid, asked="P1", code="pager.py: nothing there yet")
        self.assertTrue(scanning(), "the report is in")
        self.assertFalse(self.goal(rid, None, "plan")())


class ImplementGoal(GoalCase):
    def test_in_progress_without_submission_is_not_reached(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        self.assertFalse(self.goal(rid, tid, "implement")())

    def test_reached_by_a_pending_submission(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        reached = self.goal(rid, tid, "implement")
        self.do("implementer", "submit_change", task_id=tid, summary="paginate with validation")
        self.assertEqual(self.s.task(tid)["status"], "in_progress", "not committed yet")
        self.assertTrue(self.s.task(tid)["pending_submission"])
        self.assertTrue(reached())

    def test_reached_once_the_task_left_in_progress(self):
        rid, tid = self.in_review()  # submitted and recorded: in_review, no pending submission
        self.assertFalse(self.s.task(tid)["pending_submission"])
        self.assertTrue(self.goal(rid, tid, "implement")())

    def test_rework_with_an_open_defect_is_not_reached(self):
        rid, tid, _ = self.to_rework()
        self.assertFalse(self.goal(rid, tid, "implement")())

    def test_rework_with_every_defect_fixed_but_not_submitted_is_not_reached(self):
        rid, tid, _ = self.to_rework()
        self.fix_all(tid)
        self.assertFalse(self.goal(rid, tid, "implement")())

    def test_rework_resubmitted_is_reached(self):
        rid, tid, _ = self.to_rework()
        reached = self.goal(rid, tid, "implement")
        self.fix_all(tid)
        self.do("implementer", "submit_change", task_id=tid, summary="fixed")
        self.assertTrue(reached())

    def test_one_disputed_and_one_still_open_is_not_reached(self):
        rid, tid, d1, d2 = self.two_defects_in_rework()
        reached = self.goal(rid, tid, "implement")
        self.note(tid, "implementer", text="this is out of scope", defect_id=d1)
        self.assertEqual({d["id"]: d["status"] for d in self.s.defects(tid)}, {d1: "disputed", d2: "open"})
        self.assertFalse(reached(), "the open defect is still the implementer's to fix or to leave a note about")

    def test_every_remaining_defect_disputed_is_reached(self):
        rid, tid, d1, d2 = self.two_defects_in_rework()
        reached = self.goal(rid, tid, "implement")
        self.note(tid, "implementer", text="this is out of scope", defect_id=d1)
        self.note(tid, "implementer", text="also out of scope", defect_id=d2)
        self.assertTrue(reached())

    def test_one_disputed_and_the_other_fixed_is_reached(self):
        rid, tid, d1, d2 = self.two_defects_in_rework()
        reached = self.goal(rid, tid, "implement")
        self.note(tid, "implementer", text="this is out of scope", defect_id=d1)
        self.do("implementer", "mark_fixed", task_id=tid, defect_id=d2, note="added the check")
        # submit_change is refused while a defect has a note the planner has not ruled on: nothing is left here
        with self.assertRaises(RuleError):
            self.do("implementer", "submit_change", task_id=tid, summary="fixed")
        self.assertTrue(reached())

    def test_upheld_dispute_makes_it_unreached_again(self):
        rid, tid, did = self.disputed()
        reached = self.goal(rid, tid, "implement")
        self.assertTrue(reached())
        self.rule(tid, verdict="refuse", reason="in scope", quote=REQ[:12])
        self.assertFalse(reached(), "an upheld defect is open again: the next implementer has work")

    def test_reached_by_a_note_that_waits_for_the_planner_with_nothing_submitted(self):
        # v0.12 (design 5.12): the implementer cannot go on, so it leaves the note and ends. Before, it asked a
        # person, which was the goal of any session.
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        reached = self.goal(rid, tid, "implement")
        self.note(tid, "implementer", kind="info", text="I looked around")
        self.assertFalse(reached(), "telling the planner something is not the end of a session")
        self.note(tid, "implementer", kind="person", text="页码要不要允许 0？")
        self.assertTrue(reached())
        self.hold(tid)
        self.assertTrue(reached(), "the task left in_progress: it waits for the planner")


class ReviewGoal(GoalCase):
    def test_in_review_is_not_reached_even_with_defects_filed(self):
        rid, tid = self.in_review()
        reached = self.goal(rid, tid, "review")
        self.assertFalse(reached())
        self.report(tid)
        self.assertFalse(reached(), "filing defects is not a verdict")

    def test_reached_by_finish_review_request_changes(self):
        rid, tid = self.in_review()
        reached = self.goal(rid, tid, "review")
        self.report(tid)
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.assertTrue(reached())

    def test_reached_by_finish_review_approve(self):
        rid, tid = self.in_review()
        reached = self.goal(rid, tid, "review")
        self.do("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.assertEqual(self.s.task(tid)["status"], "accepted")
        self.assertTrue(reached())

    def test_reached_by_verify_fix_escalating_after_failed_fixes(self):
        rid, tid, did = self.to_rework()
        self.do("implementer", "mark_fixed", task_id=tid, defect_id=did, note="added the check")
        self.submit_and_record(tid, sha="sha1")
        self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=False, note="still []")
        self.do("reviewer", "finish_review", task_id=tid, verdict="request_changes")
        self.do("implementer", "mark_fixed", task_id=tid, defect_id=did, note="really added the check")
        self.submit_and_record(tid, sha="sha2")
        reached = self.goal(rid, tid, "review")
        self.assertFalse(reached())
        result = self.do("reviewer", "verify_fix", task_id=tid, defect_id=did, passed=False, note="still []")
        self.assertIn("noted", result)
        self.assertEqual(self.s.task(tid)["status"], "noted")
        self.assertTrue(reached())

    def test_reached_by_a_note_for_the_planner_even_without_a_verdict(self):
        rid, tid = self.in_review()
        reached = self.goal(rid, tid, "review")
        self.note(tid, "reviewer", text="no check covers an empty list")
        self.assertTrue(reached(), "the reviewer may end here: the planner rules, then the review goes on")


class RulingGoal(GoalCase):
    """The planner's session that rules on a task's notes (v0.12, design 5.12): over once the task has gone on,
    which it does when every note is ruled; or once the planner has asked the person."""

    def test_a_note_about_a_defect_alone_is_reached_once_ruled(self):
        rid, tid, did = self.disputed()
        self.hold(tid)
        reached = self.goal(rid, tid, "ruling")
        self.assertFalse(reached())
        self.rule(tid, verdict="let_through", reason="out of scope", quote=REQ[:12])
        self.assertTrue(reached())

    def test_the_round_limit_alone_is_reached_by_letting_its_note_through(self):
        rid, tid = self.ruling_pending()
        reached = self.goal(rid, tid, "ruling")
        self.assertFalse(reached())
        self.rule(tid, verdict="let_through", reason="the rest can be fixed")
        self.assertTrue(reached())

    def test_more_rounds_alone_do_not_end_it_the_note_still_waits(self):
        rid, tid = self.ruling_pending()
        reached = self.goal(rid, tid, "ruling")
        self.do("planner", "extend_rounds", task_id=tid, reason="the rest can be fixed")
        self.do("planner", "dismiss_defect", task_id=tid, defect_id=self.open_defects(tid)[0], reason="beyond",
                quote=REQ[:12])
        self.assertFalse(reached(), "the task still waits: its note is not ruled")

    def test_one_note_ruled_and_another_left_is_not_reached(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        first, second = self.note(tid, "implementer", text="one"), self.note(tid, "implementer", kind="person", text="two")
        self.hold(tid)
        reached = self.goal(rid, tid, "ruling")
        self.do("planner", "rule_note", task_id=tid, note_id=first, verdict="let_through", reason="fine")
        self.assertFalse(reached(), "the second note still waits for the planner")
        self.do("planner", "rule_note", task_id=tid, note_id=second, verdict="let_through", reason="fine")
        self.assertTrue(reached())

    def test_reached_by_handing_the_round_ruling_to_a_person(self):
        rid, tid = self.ruling_pending()
        reached = self.goal(rid, tid, "ruling")
        self.do("planner", "escalate", task_id=tid, question="验收者一直在提新问题，要继续吗？",
                options=["继续", "按现状交付"])
        self.assertTrue(reached())


class ReportGoal(GoalCase):
    def test_merged_task_alone_is_not_reached(self):
        rid, tid = self.merged()
        self.assertEqual((self.s.requirement(rid)["status"], self.s.task(tid)["status"]), ("approved", "merged"))
        self.assertFalse(self.goal(rid, tid, "report")())

    def test_reached_by_write_report(self):
        rid, tid = self.merged()
        reached = self.goal(rid, tid, "report")
        self.do("planner", "write_report", requirement_id=rid, text="交付了 paginate。")
        self.assertEqual(self.s.requirement(rid)["status"], "delivered")
        self.assertTrue(reached())

    def test_reached_by_a_question_about_the_report(self):
        rid, tid = self.merged()
        reached = self.goal(rid, tid, "report")
        self.do("planner", "escalate", task_id=tid, question="报告要写英文吗？", options=["中文", "英文"])
        self.assertTrue(reached())


class AnyPurpose(GoalCase):
    """An open decision on the requirement, or the requirement over, ends a session of any purpose."""

    def states(self):
        """purpose -> (rid, tid) in a state where that purpose's own goal is not reached."""
        out = {"plan": (self.submit(), None)}
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        out["implement"] = (rid, tid)
        out["review"] = self.in_review()
        out["ruling"] = self.ruling_pending()
        out["report"] = self.merged()
        return out

    def test_every_purpose_starts_unreached(self):
        for purpose, (rid, tid) in self.states().items():
            with self.subTest(purpose=purpose):
                self.assertFalse(self.goal(rid, tid, purpose)())

    def test_an_open_decision_reaches_every_purpose(self):
        for purpose, (rid, tid) in self.states().items():
            with self.subTest(purpose=purpose):
                reached = self.goal(rid, tid, purpose)
                self.escalate(rid, tid)
                self.assertIsNotNone(self.s.open_decision(rid))
                self.assertTrue(reached())

    def test_an_aborted_requirement_reaches_every_purpose(self):
        for purpose, (rid, tid) in self.states().items():
            with self.subTest(purpose=purpose):
                reached = self.goal(rid, tid, purpose)
                d = self.s.open_decision(rid)
                if d is None:
                    self.escalate(rid, tid)
                    d = self.s.open_decision(rid)
                self.do("human", "answer_decision", decision_id=d["id"], choice=len(d["options"]) - 1)
                self.assertEqual(self.s.requirement(rid)["status"], "aborted")
                self.assertIsNone(self.s.open_decision(rid), "the abort closes the question")
                self.assertTrue(reached())

    def test_a_resumed_answer_unreaches_the_implementer_again(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        reached = self.goal(rid, tid, "implement")
        did = self.escalate(rid, tid)
        self.assertTrue(reached())
        self.do("human", "answer_decision", decision_id=did, choice=0)
        self.assertEqual(self.s.task(tid)["status"], "in_progress")
        self.assertFalse(reached())

    def test_a_void_task_reaches_a_session_bound_to_it(self):
        rid = self.submit()
        tid = self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="分页从 0 开始")
        self.assertEqual(self.s.task(tid)["status"], "void")
        for purpose in ("implement", "review", "ruling"):
            with self.subTest(purpose=purpose):
                self.assertTrue(self.goal(rid, tid, purpose)())

    def test_the_goal_reads_the_store_live_through_its_own_connection(self):
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        reached = self.goal(rid, tid, "implement")
        self.assertFalse(reached())
        other = type(self.s)(self.path)  # a writer elsewhere, like the MCP server of the harness
        self.addCleanup(other.close)
        other.act("dsh", "implementer", "submit_change", task_id=tid, summary="from another connection")
        self.assertTrue(reached())


# --- scripted agents for the fake harness, used as "fake:tests.test_session_end_goals:<name>" ------

BG_JOB = ("import os, sys, time\n"
          "with open(sys.argv[1], 'a') as f: f.write(f'{os.getpid()}\\n')\n"
          "time.sleep(float(sys.argv[2]))\n"
          "if sys.argv[3] != '-':\n"
          "    with open(sys.argv[3], 'w') as f: f.write('all tests passed\\n')\n")


def _out(name: str) -> str:
    return os.path.join(os.environ["FH_BG_DIR"], name)


def _log(agent, **extra) -> None:
    with open(_out("invocations.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"purpose": agent.purpose, "session": agent.session, "nudge": agent.nudge,
                            "pid": os.getpid(), **extra}) + "\n")


def _background(seconds: float, result: str | None) -> None:
    """Start a detached job (own session, like dsh's bash), tagged with FH_BG_DIR so a leak is found."""
    subprocess.Popen([sys.executable, "-c", BG_JOB, _out("bg_pids"), str(seconds), result or "-",
                      os.environ["FH_BG_DIR"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    time.sleep(1.2)  # the turn goes on a little longer than one poll of the process table


def _submit_good(agent) -> str:
    agent.write("pager.py", scenarios.GOOD)
    agent.write("test_pager.py", scenarios.TESTS)
    return str(agent.call("submit_change", summary="paginate with validation"))


def waits_for_background(agent) -> str:
    """First turn: start the tests in the background and end the turn. Resumed: read the result and submit."""
    _log(agent)
    task = agent.call("get_task")
    if task["latest_change"] is not None:
        return scenarios.implementer(agent)
    if not agent.nudge:
        _background(1.5, _out("result.txt"))
        return "the tests are running in the background"
    if not os.path.exists(_out("result.txt")):
        return "resumed before the background job finished"
    return _submit_good(agent)


def never_submits(agent) -> str:
    _log(agent)
    agent.call("get_task")
    return "nothing done"


def keeps_working_after_submit(agent) -> str:
    """Submits, then goes on tidying up in the same turn; the turn must not be cut off."""
    _log(agent)
    task = agent.call("get_task")
    if task["latest_change"] is not None:
        return scenarios.implementer(agent)
    result = _submit_good(agent)
    time.sleep(1.5)
    with open(_out("tidied.txt"), "w", encoding="utf-8") as f:
        f.write("done\n")
    return result


def long_background(agent) -> str:
    """Starts a job that never finishes in time, and never submits."""
    _log(agent)
    agent.call("get_task")
    if not agent.nudge:
        _background(120, None)
    return "still waiting"


def hangs_silently(agent) -> str:
    """Reads its task, then hangs: no output, no process, no CPU, as a harness stuck on a call would."""
    _log(agent)
    agent.call("get_task")
    time.sleep(120)
    return "never"


def trains_for_a_while(agent) -> str:
    """A long step that prints nothing but keeps a child busy on the CPU, then submits."""
    _log(agent)
    agent.call("get_task")
    subprocess.run([sys.executable, "-c", "import time\nend = time.time() + 7\nwhile time.time() < end: pass"])
    return _submit_good(agent)


def edits_back_and_forth(agent) -> str:
    """Talks all the time and keeps rewriting the same file between two versions; never submits."""
    _log(agent)
    agent.call("get_task")
    for i in range(1000):
        print(f"trying again ({i})", flush=True)
        agent.write("pager.py", scenarios.GOOD if i % 2 else "# not yet\n")
        time.sleep(0.05)
    return "gave up"


def talks_while_it_writes(agent) -> str:
    """Talks all the time, but the code grows with every line it says, then it submits."""
    _log(agent)
    agent.call("get_task")
    for i in range(60):
        print(f"writing part {i}", flush=True)
        agent.write("notes.txt", "".join(f"part {k}\n" for k in range(i + 1)))
        time.sleep(0.05)
    return _submit_good(agent)


# --- end to end ---------------------------------------------------------------------------------

def _alive(pid: int) -> bool:
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


class EndToEnd(FlowCase):
    IMPLEMENTER = ""

    def setUp(self):
        super().setUp()
        # When an implementer goes nowhere twice, the planner gets a note (v0.12). Here it puts the note to the
        # person at once, so these flows stop after the sessions they are about.
        os.environ["FH_RULING_MODE"] = "escalate"
        self.bg = os.path.join(self.tmp, "bg")
        os.makedirs(self.bg)
        os.environ["FH_BG_DIR"] = self.bg
        self.addCleanup(self.no_leftovers)
        if self.IMPLEMENTER:
            self.config("harness.implementer", f"fake:{ME}:{self.IMPLEMENTER}")
        self.config("timeout", "60")

    def config(self, key: str, value: str) -> None:
        code, out = self.cli("config", key, value)
        self.assertEqual(code, 0, out)

    def no_leftovers(self) -> None:
        """Nothing a session started may outlive it: background jobs (tagged with FH_BG_DIR) and every
        harness process group the store recorded."""
        out = subprocess.run(["ps", "-axo", "pid=,pgid=,command="], capture_output=True, text=True,
                             env={**os.environ, "LC_ALL": "C"}).stdout
        groups = set()
        if os.path.exists(os.path.join(self.home, "freehands.db")):
            groups = {s["pgid"] for s in self.store().sessions() if s["pgid"]}
        leaked = []
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            pid, pgid, command = int(parts[0]), int(parts[1]), parts[2]
            if pid == os.getpid():
                continue
            if self.bg in command or pgid in groups:
                leaked.append(line.strip())
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        self.assertEqual(leaked, [], "processes left behind by a session")

    def invocations(self, purpose: str = "implement") -> list[dict]:
        path = os.path.join(self.bg, "invocations.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [r for r in map(json.loads, f) if r["purpose"] == purpose]

    def by_session(self, purpose: str = "implement") -> list[list[dict]]:
        groups: dict[str, list[dict]] = {}
        for r in self.invocations(purpose):
            groups.setdefault(r["session"], []).append(r)
        return list(groups.values())

    def bg_pids(self) -> list[int]:
        path = os.path.join(self.bg, "bg_pids")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [int(x) for x in f.read().split()]

    def raw_invocations(self, purpose: str = "implement") -> list[int]:
        """Per raw log of `purpose` sessions, in order: how many harness invocations it records."""
        counts = []
        for path in sorted(glob.glob(os.path.join(self.home, "raw", f"*-R-1-{purpose}-*.jsonl"))):
            with open(path, encoding="utf-8") as f:
                counts.append(f.read().count("--- end of invocation ---"))
        return counts

    def sessions(self, purpose: str = "implement") -> list[dict]:
        return [s for s in self.store().sessions("R-1") if s["purpose"] == purpose]

    def assert_went_to_the_planner(self) -> None:
        """Two sessions that moved nothing: the system's note for the planner, who (in these flows) asks."""
        store = self.store()
        (note,) = store.memos("R-1")
        self.assertEqual((note["author"], note["topic"]), ("system", "stalled"))
        self.assertIn(f"{MAX_STALLS} sessions in a row", note["text"])
        d = store.open_decision("R-1")
        self.assertIsNotNone(d)
        self.assertEqual((d["role"], d["task_id"]), ("planner", "T-1"))

    def assert_nudges(self, session: dict, n: int) -> None:
        error = session["error"] or ""
        for i in range(1, n + 1):
            self.assertIn(f"nudged ({i})", error)
        self.assertNotIn(f"nudged ({n + 1})", error)

    def assert_resumed_in_the_same_session(self, invocations: list[dict], nudges: int) -> None:
        self.assertEqual(len(invocations), 1 + nudges, invocations)
        self.assertEqual(len({r["session"] for r in invocations}), 1)
        self.assertEqual(invocations[0]["nudge"], "")
        for r in invocations[1:]:
            self.assertEqual(r["nudge"], prompts.CONTINUE)


class WaitsForItsBackgroundJob(EndToEnd):
    IMPLEMENTER = "waits_for_background"

    def test_waits_then_nudges_once_and_the_requirement_is_delivered(self):
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(self.purposes(), ["converse", "plan", "implement", "review", "report"])
        impl = self.sessions()[0]
        self.assertEqual((impl["progressed"], impl["ok"]), (1, 1), impl["error"])
        self.assert_nudges(impl, 1)
        self.assertNotIn("nudging anyway", impl["error"])
        self.assert_resumed_in_the_same_session(self.invocations(), 1)
        self.assertEqual(self.raw_invocations(), [2])
        self.assertEqual(scenarios.GOOD.strip(), self.main_file("pager.py"))
        pids = self.bg_pids()
        self.assertEqual(len(pids), 1)
        self.assertFalse(_alive(pids[0]))
        # the other sessions reached their goal in their first turn: no nudges
        for purpose in ("plan", "review", "report"):
            self.assertNotIn("nudged", self.sessions(purpose)[0]["error"] or "", purpose)
            self.assertEqual(self.raw_invocations(purpose), [1], purpose)


class NeverSubmits(EndToEnd):
    IMPLEMENTER = "never_submits"

    def run_until_question(self) -> None:
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)

    def assert_stalled(self, nudges: int) -> None:
        sessions = self.sessions()
        self.assertEqual(len(sessions), MAX_STALLS)
        self.assertEqual([s["progressed"] for s in sessions], [0] * MAX_STALLS)
        for s in sessions:
            self.assert_nudges(s, nudges)
        groups = self.by_session()
        self.assertEqual(len(groups), MAX_STALLS)
        for g in groups:
            self.assert_resumed_in_the_same_session(g, nudges)
        self.assertEqual(self.raw_invocations(), [1 + nudges] * MAX_STALLS)
        self.assert_went_to_the_planner()

    def test_default_two_nudges_then_no_progress_and_a_question(self):
        self.run_until_question()
        self.assert_stalled(2)

    def test_config_nudges_one_is_honoured(self):
        self.config("nudges", "1")
        self.run_until_question()
        self.assert_stalled(1)

    def test_config_nudges_zero_never_resumes(self):
        self.config("nudges", "0")
        self.run_until_question()
        self.assert_stalled(0)
        for s in self.sessions():
            self.assertNotIn("nudged", s["error"] or "")


class NotCutOffAfterTheGoal(EndToEnd):
    IMPLEMENTER = "keeps_working_after_submit"

    def test_the_turn_that_submitted_runs_to_its_end_and_is_not_nudged(self):
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(os.path.join(self.bg, "tidied.txt")),
                        "the implementer was cut off after it submitted")
        impl = self.sessions()[0]
        self.assertEqual((impl["ok"], impl["progressed"]), (1, 1), impl["error"])
        self.assertNotIn("nudged", impl["error"] or "")
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")


class BackgroundOutlivesTheWait(EndToEnd):
    IMPLEMENTER = "long_background"

    def test_nudged_anyway_when_background_work_shows_no_sign_of_life_and_the_job_dies_with_the_session(self):
        self.config("stall", "2")
        self.config("nudges", "1")
        self.submit_and_approve()
        started = time.time()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertLess(time.time() - started, 40, "the 120 s job was waited for")
        sessions = self.sessions()
        self.assertEqual(len(sessions), MAX_STALLS)
        for s in sessions:
            self.assertIn("background work still running but stuck", s["error"])
            self.assertIn("nudging anyway", s["error"])
            self.assert_nudges(s, 1)
            self.assertEqual(s["progressed"], 0)
        for g in self.by_session():
            self.assert_resumed_in_the_same_session(g, 1)
        pids = self.bg_pids()
        self.assertEqual(len(pids), MAX_STALLS, "one detached job per session")
        for pid in pids:
            self.assertFalse(_alive(pid), f"background job {pid} outlived its session")

    def test_session_timeout_while_waiting_fails_the_session_and_kills_the_job(self):
        self.config("timeout", "4")
        self.config("stall", "30")
        self.submit_and_approve()
        started = time.time()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertLess(time.time() - started, 40)
        sessions = self.sessions()
        self.assertEqual(len(sessions), MAX_STALLS)
        for s in sessions:
            self.assertEqual(s["ok"], 0)
            self.assertIn("timed out", s["error"])
            self.assertNotIn("nudged", s["error"])
            self.assertGreaterEqual(s["seconds"], 3.5)
        for pid in self.bg_pids():
            self.assertFalse(_alive(pid), f"background job {pid} outlived its session")


class StuckNotSlow(EndToEnd):
    def test_a_silent_hang_is_stuck_twice_then_a_person_is_asked_with_no_hard_limit(self):
        self.config("harness.implementer", f"fake:{ME}:hangs_silently")
        self.config("timeout", "0")
        self.config("stall", "2")
        self.submit_and_approve()
        started = time.time()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertLess(time.time() - started, 40, "a 120 s hang was waited out")
        sessions = self.sessions()
        self.assertEqual(len(sessions), MAX_STALLS)
        for s in sessions:
            self.assertEqual((s["ok"], s["progressed"]), (0, 0))
            self.assertIn("stuck", s["error"])
            self.assertNotIn("timed out", s["error"])
            self.assertNotIn("nudged", s["error"], "a stuck turn is cut off, not nudged")
        self.assert_went_to_the_planner()

    def test_a_long_silent_step_busy_on_cpu_outlives_stall_and_is_delivered(self):
        self.config("harness.implementer", f"fake:{ME}:trains_for_a_while")
        self.config("timeout", "0")
        self.config("stall", "3")
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        impl = self.sessions()[0]
        self.assertEqual((impl["ok"], impl["progressed"]), (1, 1), impl["error"])
        self.assertGreater(impl["seconds"], 6.5)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")


class Spinning(EndToEnd):
    def test_an_agent_that_talks_and_undoes_its_edits_is_spinning_twice_then_a_person_is_asked(self):
        self.config("harness.implementer", f"fake:{ME}:edits_back_and_forth")
        self.config("timeout", "0")
        self.config("churn", "2")
        self.submit_and_approve()
        started = time.time()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertLess(time.time() - started, 40)
        sessions = self.sessions()
        self.assertEqual(len(sessions), MAX_STALLS)
        for s in sessions:
            self.assertEqual((s["ok"], s["progressed"]), (0, 0))
            self.assertIn("spinning", s["error"])
        self.assert_went_to_the_planner()

    def test_an_agent_that_talks_while_its_code_grows_is_left_alone_and_delivered(self):
        self.config("harness.implementer", f"fake:{ME}:talks_while_it_writes")
        self.config("timeout", "0")
        self.config("churn", "1")
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        impl = self.sessions()[0]
        self.assertEqual((impl["ok"], impl["progressed"]), (1, 1), impl["error"])
        self.assertNotIn("spinning", impl["error"] or "")
        self.assertGreater(impl["seconds"], 2.5)


if __name__ == "__main__":
    unittest.main()
