"""End-to-end tests of the scheduler, the command line and gitops, driven by the fake harness.

Every session is a real subprocess (the fake harness plus the MCP server), but no model is
called: the agents are the scripted functions in tests/scenarios.py, steered by FH_* env vars.
The command line runs in-process through freehands.cli.main with --home in a temp directory.

Run:  python3 -m unittest tests.test_flow -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from freehands import cli, gitops  # noqa: E402
from freehands.store import RuleError, Store  # noqa: E402
from tests import scenarios  # noqa: E402

FAKE = {role: f"fake:tests.scenarios:{role}" for role in ("planner", "implementer", "reviewer", "researcher")}
REPORT_TEXT = "交付了 paginate，检查项都已覆盖。"


# --- extra scripted agents, used through "fake:tests.test_flow:<name>" --------------------------

def reviewer_accepts_rulings(agent) -> str:
    """A reviewer that files the missing-validation defect once, on the first change only, and
    approves every later change: it accepts whatever the planner ruled in between."""
    task = agent.call("get_task")
    code = agent.read("pager.py") if os.path.exists(os.path.join(agent.cwd, "pager.py")) else ""
    for d in task["defects"]:
        if d["status"] == "fixed":
            agent.call("verify_fix", defect_id=d["id"], passed="raise ValueError" in code, note="checked")
    if task["task"]["round"] == 0 and "raise ValueError" not in code:
        check = next(c["id"] for c in task["acceptance_checks"] if "ValueError" in c["text"])
        agent.call("report_defect", check_id=check, file="pager.py", summary="paginate([1], 0, 1) returns []")
    open_now = [d for d in agent.call("get_task")["defects"] if d["status"] == "open"]
    agent.try_call("finish_review", verdict="request_changes" if open_now else "approve")
    return "reviewed"


def implementer_submits_then_asks(agent) -> str:
    """The first session writes the task's files, submits, and then leaves the planner a note that only the
    person can decide, in the same session. After that it is the honest implementer."""
    task = agent.call("get_task")
    if task["latest_change"] is not None or task["human_answers"]:
        return scenarios.implementer(agent)
    agent.write("pager.py", scenarios.BUGGY)
    agent.write("test_pager.py", scenarios.TESTS)
    agent.call("submit_change", summary="paginate, first version")
    agent.call("leave_note", kind="person", text="The requirement does not say whether page 0 is allowed.")
    return "submitted, then left a note"


WIP = "# half done, not submitted\n"


def implementer_waits_on_t1(agent) -> str:
    """On T-1 the first session leaves uncommitted work in its worktree and a note that only the person can
    decide, and submits nothing; every other task gets the honest implementer."""
    task = agent.call("get_task")
    if task["task"]["id"] != "T-1" or task["human_answers"]:
        return scenarios.implementer(agent)
    agent.write("pager.py", WIP)
    agent.write("scratch.txt", "my notes\n")
    agent.call("leave_note", kind="person", text="T-1: pages from 1 or from 0? Only the person knows.")
    return "left a note"


# --- helpers ------------------------------------------------------------------------------------

def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()


class FlowCase(unittest.TestCase):
    """A fresh FreeHands home with fake harnesses for every role, and a clean FH_* environment.

    With SHARED = True the home is built once per class by `build()`, and every test only reads
    the state it left (the flows are slow enough that repeating them per test adds up)."""

    SHARED = False

    @classmethod
    def setUpClass(cls):
        if cls.SHARED:
            fx = cls()
            fx._open(cls.addClassCleanup)
            fx.build()
            cls._fx = fx

    def setUp(self):
        if self.SHARED:
            self.__dict__.update({k: v for k, v in self._fx.__dict__.items() if not k.startswith("_")})
        else:
            self._open(self.addCleanup)
            self.build()

    def build(self) -> None:
        """The flow to run before the tests look. Per test, or once per class when SHARED."""

    def _open(self, cleanup) -> None:
        self._closer = cleanup
        self.tmp = tempfile.mkdtemp(prefix="fh-flow-")
        self.home = os.path.join(self.tmp, "home")
        env = mock.patch.dict(os.environ)
        env.start()
        cleanup(env.stop)
        for key in list(os.environ):
            if key.startswith("FH_") or key.startswith("FREEHANDS_"):
                del os.environ[key]
        os.environ["PYTHONPATH"] = REPO + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
        cleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.init()

    def init(self, **harness):
        specs = {**FAKE, **harness}
        for spec in specs.values():  # never let a test reach a real, paid harness
            assert spec.startswith("fake:"), spec
        code, out = self.cli("init", "--planner", specs["planner"], "--implementer", specs["implementer"],
                             "--reviewer", specs["reviewer"], "--researcher", specs["researcher"])
        self.assertEqual(code, 0, out)
        self.repo = self.store().config("repo")

    def cli(self, *argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--home", self.home, *argv])
        return code, out.getvalue() + err.getvalue()

    def run_fh(self) -> tuple[int, str]:
        store = self.store()
        for role in ("planner", "implementer", "reviewer", "researcher"):
            assert store.config(f"harness.{role}").startswith("fake:")
        return self.cli("run")

    def store(self) -> Store:
        store = Store(os.path.join(self.home, "freehands.db"))
        getattr(self, "_closer", self.addCleanup)(store.close)
        return store

    def set_modes(self, **modes: str) -> None:
        for key, value in modes.items():
            os.environ[key] = value

    def submit_and_approve(self, text: str = scenarios.REQUIREMENT, rid: str = "R-1") -> None:
        code, out = self.cli("submit", text)
        self.assertEqual(code, 0, out)
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.store().requirement(rid)["status"], "awaiting_approval")
        code, out = self.cli("approve", rid)
        self.assertEqual(code, 0, out)

    def main_files(self) -> list[str]:
        return git(self.repo, "ls-tree", "-r", "--name-only", "main").splitlines()

    def main_file(self, path: str) -> str:
        return git(self.repo, "show", f"main:{path}")

    def events(self, action: str, ok: bool | None = None) -> list[dict]:
        return [e for e in self.store().events() if e["action"] == action and (ok is None or bool(e["ok"]) == ok)]

    def purposes(self, rid: str = "R-1") -> list[str]:
        return [s["purpose"] for s in self.store().sessions(rid)]

    def branch(self, task_id: str) -> str:
        home_id = self.store().config("home_id")
        self.assertTrue(home_id, "init did not store a home_id")
        return gitops.branch_name(home_id, task_id)

    def impl(self, task_id: str) -> str:
        return gitops.impl_path(self.home, task_id)

    def branches(self) -> list[str]:
        return sorted(git(self.repo, "branch", "--list", "--format=%(refname:short)", "freehands/*").splitlines())

    def worktrees(self) -> list[str]:
        return [line.split(" ", 1)[1] for line in git(self.repo, "worktree", "list", "--porcelain").splitlines()
                if line.startswith("worktree ")]


# --- the happy path -----------------------------------------------------------------------------

class BeforeApproval(FlowCase):
    def build(self):
        self.cli("submit", scenarios.REQUIREMENT)
        self.first_code, self.first_out = self.run_fh()

    def test_first_run_stops_with_exit_3_for_plan_approval(self):
        self.assertEqual(self.first_code, 3, self.first_out)
        self.assertIn("needs approval", self.first_out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "awaiting_approval")
        self.assertEqual(store.current_task("R-1")["status"], "todo")
        self.assertEqual(self.purposes(), ["converse", "plan"])

    def test_no_work_starts_before_approval(self):
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.purposes(), ["converse", "plan"], "running again before approval must not start any agent")
        self.assertEqual(self.store().current_task("R-1")["status"], "todo")
        self.assertEqual(git(self.repo, "branch", "--list", "freehands/*"), "")


class HappyPath(FlowCase):
    SHARED = True

    def build(self):
        self.cli("submit", scenarios.REQUIREMENT)
        self.first_code, self.first_out = self.run_fh()
        self.approve_code, self.approve_out = self.cli("approve", "R-1")
        self.code, self.out = self.run_fh()

    def test_approve_then_run_delivers_with_exit_0(self):
        self.assertEqual((self.first_code, self.approve_code), (3, 0), self.first_out + self.approve_out)
        self.assertEqual(self.code, 0, self.out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(store.current_task("R-1")["status"], "merged")

    def test_delivery_report_is_stored_and_printed(self):
        self.assertEqual(self.store().requirement("R-1")["report"], REPORT_TEXT)
        self.assertIn("=== delivery report ===\n" + REPORT_TEXT, self.out)

    def test_session_sequence_is_plan_implement_review_rework_review_report(self):
        self.assertEqual(self.purposes(), ["converse", "plan", "implement", "review", "implement", "review", "report"])

    def test_code_is_on_main(self):
        self.assertEqual(self.main_file("pager.py"), (scenarios.GOOD + "# fixed D-1\n").strip())
        self.assertEqual(self.main_file("test_pager.py"), scenarios.TESTS.strip())
        with open(os.path.join(self.repo, "pager.py"), encoding="utf-8") as f:  # the checkout moved too
            self.assertIn("raise ValueError", f.read())

    def test_main_log_has_the_task_commits_with_submission_trailers(self):
        changes = self.store()._all("SELECT * FROM changes WHERE task_id = 'T-1' ORDER BY id")
        self.assertEqual(len(changes), 2)
        log = git(self.repo, "log", "main", "--format=%H%n%B%n--end--")
        for change in changes:
            self.assertIn(change["sha"], log)
            self.assertIn(f"{gitops.TRAILER}: {change['submission']}", log)
        subjects = git(self.repo, "log", "main", "--format=%s").splitlines()
        self.assertTrue(any(s.startswith("T-1 round 0:") for s in subjects), subjects)
        self.assertTrue(any(s.startswith("T-1 round 1:") for s in subjects), subjects)
        self.assertEqual(git(self.repo, "rev-parse", "main"), git(self.repo, "rev-parse", self.branch("T-1")))

    def test_file_outside_the_tasks_list_is_committed_and_is_listed_as_unplanned(self):
        # v0.12, stage 0 (design 7.3): until then notes.txt was left out of every commit, without an error.
        self.assertIn("notes.txt", self.main_files())
        self.assertIn("notes.txt", git(self.repo, "ls-tree", "-r", "--name-only", self.branch("T-1")).splitlines())
        changes = self.store()._all("SELECT * FROM changes WHERE task_id = 'T-1' ORDER BY id")
        self.assertEqual([json.loads(c["ignored"]) for c in changes], [[], []], "nothing was left out")
        self.assertEqual([json.loads(c["unplanned"]) for c in changes], [["notes.txt"], []],
                         "listed on the change that touched it, not on the next one")
        self.assertIn("changed though the plan did not name them: ['notes.txt']", self.out)

    def test_no_refused_actions_on_the_happy_path(self):
        refused = [(e["action"], e["detail"]) for e in self.store().events() if not e["ok"]]
        self.assertEqual(refused, [])

    def test_every_session_token_is_revoked_at_the_end(self):
        self.assertEqual([s["n"] for s in self.store().sessions() if s["valid"]], [])

    def test_branch_is_named_after_the_home_and_the_task(self):
        home_id = self.store().config("home_id")
        self.assertRegex(home_id, r"^[0-9a-f]{6}$")
        self.assertEqual(self.branches(), [f"freehands/{home_id}/T-1"])

    def test_the_merged_task_worktree_is_removed(self):
        impl = self.impl("T-1")
        self.assertFalse(os.path.exists(impl), "the merged task's worktree is still there")
        self.assertNotIn(os.path.realpath(impl), [os.path.realpath(w) for w in self.worktrees()])

    def test_commits_are_made_as_freehands_not_the_user(self):
        authors = set(git(self.repo, "log", "main", "--format=%an <%ae>|%cn <%ce>", "--grep", gitops.TRAILER)
                      .splitlines())
        identity = f"{gitops.IDENTITY['GIT_AUTHOR_NAME']} <{gitops.IDENTITY['GIT_AUTHOR_EMAIL']}>"
        self.assertEqual(authors, {f"{identity}|{identity}"})


class AfterDelivery(FlowCase):
    def build(self):
        self.submit_and_approve()
        self.assertEqual(self.run_fh()[0], 0)

    def test_running_again_after_delivery_starts_nothing(self):
        before = len(self.store().sessions())
        main_before = git(self.repo, "rev-parse", "main")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.store().sessions()), before)
        self.assertEqual(git(self.repo, "rev-parse", "main"), main_before)


class SubprocessExitCodes(FlowCase):
    """The same happy path through `python3 -m freehands`, to see the real process exit codes."""

    def test_python_m_freehands_exits_3_then_0(self):
        env = {**os.environ, "FREEHANDS_HOME": self.home}

        def fh(*argv):
            return subprocess.run([sys.executable, "-m", "freehands", *argv], cwd=self.tmp, env=env,
                                  capture_output=True, text=True, timeout=120)

        self.assertEqual(fh("submit", scenarios.REQUIREMENT).returncode, 0)
        first = fh("run")
        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        self.assertEqual(fh("approve", "R-1").returncode, 0)
        second = fh("run")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("=== delivery report ===", second.stdout)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")


# --- the person does not agree with the plan (design 5.13: they say so, and the planner plans again) -------

class Replan(FlowCase):
    NOTE = "请把每页条数的默认值也写进检查项"

    def build(self):
        self.cli("submit", scenarios.REQUIREMENT)
        self.assertEqual(self.run_fh()[0], 3)
        code, out = self.cli("say", "R-1", self.NOTE)  # instead of approving the plan that is shown
        self.assertEqual(code, 0, out)
        self.code, self.out = self.run_fh()

    def test_what_the_person_said_is_stored_verbatim(self):
        turns = self.store().turns("R-1")
        self.assertEqual([(t["who"], t["kind"], t["text"]) for t in turns], [("person", "say", self.NOTE)])
        self.assertEqual(self.store().notes("R-1"), [])

    def test_old_task_is_void_and_kept(self):
        store = self.store()
        self.assertEqual(store.task("T-1")["status"], "void")
        self.assertEqual(len(store.checks("T-1")), 2, "the voided plan's checks are kept for reference")

    def test_next_plan_waits_for_approval_and_includes_what_they_said(self):
        self.assertEqual(self.code, 3, self.out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "awaiting_approval")
        self.assertEqual(store.current_task("R-1")["id"], "T-2")
        self.assertIn("Revised after: " + self.NOTE, [c["text"] for c in store.checks("T-2")])
        # Each time: the planner's turn in the conversation (it has nothing to ask), then the plan.
        self.assertEqual(self.purposes(), ["converse", "plan", "converse", "plan"])

    def test_replanned_requirement_delivers_on_the_new_task_only(self):
        self.cli("approve", "R-1")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(store.task("T-1")["status"], "void")
        self.assertEqual(store.task("T-2")["status"], "merged")
        self.assertEqual(self.branches(), [self.branch("T-2")])

    def test_once_the_plan_is_approved_the_person_no_longer_sets_it_aside(self):
        self.cli("approve", "R-1")
        code, out = self.cli("say", "R-1", "again")
        self.assertEqual(code, 2)
        self.assertIn("is approved and the work is under way", out)
        self.assertEqual(self.store().task("T-2")["status"], "todo")


# --- the planner asks before it plans (design 5.13: in the conversation) ----------------------------------

class PlannerAsksFirst(FlowCase):
    def build(self):
        self.set_modes(FH_PLAN_MODE="ask")
        self.cli("submit", scenarios.REQUIREMENT)
        self.code, self.out = self.run_fh()

    def test_run_exits_3_with_the_planners_question(self):
        self.assertEqual(self.code, 3, self.out)
        self.assertIn("WAITING FOR A PERSON", self.out)
        self.assertIn("ValueError 还是 TypeError", self.out)
        store = self.store()
        self.assertIsNone(store.open_decision("R-1"), "a turn of the conversation, not a question with options")
        self.assertEqual([(t["who"], t["kind"], t["text"]) for t in store.turns("R-1")],
                         [("planner", "ask", scenarios.QUESTION)])
        self.assertEqual(store.requirement("R-1")["status"], "talking")
        self.assertIsNone(store.current_task("R-1"))

    def test_running_again_while_waiting_starts_no_session(self):
        before = self.purposes()
        code, _ = self.run_fh()
        self.assertEqual(code, 3)
        self.assertEqual(self.purposes(), before)
        self.assertEqual(before, ["converse", "plan"])

    def test_the_planner_cannot_plan_or_ask_again_while_the_person_has_not_answered(self):
        store = self.store()
        for action, args in (("reply", {"kind": "ask", "text": "还有一个问题"}),
                             ("create_task", {"title": "t", "spec": "s", "files": ["a.py"], "checks": ["a", "b"]})):
            with self.assertRaises(RuleError) as caught:
                store.act("agy", "planner", action, requirement_id="R-1", **args)
            self.assertIn("talking", str(caught.exception) + store.requirement("R-1")["status"])
        self.assertEqual(len(store.turns("R-1")), 1, "a refused turn is not a turn")

    def test_an_empty_turn_is_refused_and_the_requirement_goes_on_waiting(self):
        code, out = self.cli("say", "R-1", "  ")
        self.assertEqual(code, 2)
        self.assertIn("say something", out)
        self.assertEqual(self.store().requirement("R-1")["status"], "talking")

    def test_answer_then_run_continues_to_a_plan(self):
        code, out = self.cli("say", "R-1", "用 ValueError")
        self.assertEqual(code, 0, out)
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "awaiting_approval")
        self.assertEqual(store.current_task("R-1")["id"], "T-1")
        self.assertEqual([(t["who"], t["text"]) for t in store.turns("R-1")],
                         [("planner", scenarios.QUESTION), ("person", "用 ValueError")])
        self.assertEqual(store.decisions("R-1"), [])
        self.assertEqual(self.purposes(), ["converse", "plan", "converse", "plan"])

    def test_answer_then_approve_then_run_delivers(self):
        self.cli("say", "R-1", "用 ValueError")
        self.assertEqual(self.run_fh()[0], 3)
        self.cli("approve", "R-1")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")


# --- the implementer disputes a defect ----------------------------------------------------------

class DisputeChecks:
    """What every flow shows where the implementer leaves the planner a note against a defect, whatever the
    ruling (v0.12; before, `dispute_defect` and `rule_dispute`)."""

    def test_ruling_session_runs_before_anyone_works_on_the_task_again(self):
        purposes = self.purposes()
        # plan, implement (round 0), review (files D-1), implement (leaves a note against D-1), ruling, ...
        self.assertEqual(purposes[:6], ["converse", "plan", "implement", "review", "implement", "ruling"], purposes)
        sessions = self.store().sessions("R-1")
        self.assertEqual(sessions[5]["role"], "planner")
        self.assertTrue(sessions[4]["progressed"], "the session that left the note moved the defect, so it is progress")

    def test_submit_is_refused_while_a_defect_has_a_note(self):
        refused = self.events("submit_change", ok=False)
        self.assertEqual(len(refused), 1)
        self.assertIn("you left a note about these defects: D-1", json.loads(refused[0]["detail"])["refused"])

    def test_only_the_planner_rules_on_the_note(self):
        self.assertEqual([e["role"] for e in self.events("rule_note", ok=True)], ["planner"])
        (note,) = self.store().memos("R-1")
        self.assertEqual((note["author"], note["defect_id"], note["status"]), ("implementer", "D-1", "ruled"))

    def test_requirement_is_delivered_and_the_person_was_never_asked(self):
        self.assertEqual(self.code, 0, self.out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(store.current_task("R-1")["status"], "merged")
        self.assertEqual(store.decisions("R-1"), [])


class DisputeUpheld(DisputeChecks, FlowCase):
    SHARED = True

    def build(self):
        self.set_modes(FH_IMPL_MODE="dispute", FH_RULING_MODE="uphold")
        self.submit_and_approve()
        self.code, self.out = self.run_fh()

    def test_upheld_defect_is_fixed_and_verified(self):
        store = self.store()
        d1 = store.defects("T-1")[0]
        self.assertEqual((d1["id"], d1["status"], d1["closed_by"], d1["disputed"]), ("D-1", "closed", "reviewer", 1))
        self.assertEqual(d1["ruling_note"], "ruled")
        self.assertTrue(store.requirement("R-1")["text"].startswith(d1["ruling_quote"]))
        self.assertIn("raise ValueError", self.main_file("pager.py"))

    def test_the_refusal_sent_it_back_to_the_implementer_without_a_round(self):
        self.assertEqual(self.purposes()[6], "implement")
        self.assertEqual(self.store().task("T-1")["round"], 1, "the one round is the review's, not the refusal's")


class DisputeDismissed(DisputeChecks, FlowCase):
    SHARED = True

    def build(self):
        # A reviewer who files the defect once and accepts the planner's ruling afterwards.
        self.store().set_config("harness.reviewer", "fake:tests.test_flow:reviewer_accepts_rulings")
        self.set_modes(FH_IMPL_MODE="dispute", FH_RULING_MODE="dismiss")
        self.submit_and_approve()
        self.code, self.out = self.run_fh()

    def test_dismissed_defect_is_closed_by_the_planner_and_never_fixed(self):
        d1 = self.store().defects("T-1")[0]
        self.assertEqual((d1["status"], d1["closed_by"]), ("closed", "planner"))
        self.assertEqual(self.main_file("pager.py"), scenarios.BUGGY.strip())

    def test_with_nothing_left_to_fix_the_same_change_is_reviewed_again(self):
        # The planner closed the only defect: no implementer session with nothing to do, and nobody but a
        # reviewer accepts the work.
        self.assertEqual(self.purposes(), ["converse", "plan", "implement", "review", "implement", "ruling", "review",
                                           "report"])
        self.assertEqual(len(self.store()._all("SELECT * FROM changes")), 1)


class DisputeDismissedStrictReviewer(FlowCase):
    def test_dismissal_loop_with_a_strict_reviewer_ends_at_a_person(self):
        # The strict reviewer files the same problem again after every dismissal. The planner cannot go on
        # ruling for ever: the store makes it ask the person, rather than spin until the step fuse blows.
        self.set_modes(FH_IMPL_MODE="dispute", FH_RULING_MODE="dismiss")
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        d = self.store().open_decision("R-1")
        self.assertEqual((d["role"], d["task_id"]), ("planner", "T-1"), "only the planner asks")
        self.assertEqual(d["options"], ["继续", "按现状交付", "终止这个需求"])
        self.assertEqual(self.store().task("T-1")["status"], "noted")
        refused = [json.loads(e["detail"])["refused"] for e in self.store().events() if not e["ok"]]
        self.assertEqual([r for r in refused if "left a note about" not in r], [], "the planner asked unprompted")


# --- the reviewer never runs out of things to say -----------------------------------------------

def picky_to_the_person(case: FlowCase) -> None:
    case.set_modes(FH_REVIEW_MODE="picky", FH_RULING_MODE="extend")
    case.submit_and_approve()
    case.code, case.out = case.run_fh()


class PickyReviewer(FlowCase):
    SHARED = True

    def build(self):
        picky_to_the_person(self)

    def test_round_cap_runs_planner_ruling_then_the_planner_asks_a_person(self):
        self.assertEqual(self.code, 3, self.out)
        self.assertEqual(self.purposes().count("ruling"), 2, self.purposes())  # it rules once, then it must ask
        task = self.store().task("T-1")
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "rework"))
        self.assertEqual(task["round_limit"], 7)  # ROUND_LIMIT 4 exceeded at round 5, extended by 2
        self.assertEqual(task["round"], 8)
        notes = self.store().memos("R-1")
        self.assertEqual([(n["author"], n["topic"], n["verdict"]) for n in notes],
                         [("system", "rounds", "let_through"), ("system", "rounds", None)])
        self.assertEqual([c["kind"] for c in self.store().plan_changes("R-1")], ["rounds"])

    def test_the_ruling_session_runs_right_after_the_first_cap(self):
        sessions = self.store().sessions("R-1")
        ruling = next(i for i, s in enumerate(sessions) if s["purpose"] == "ruling")
        self.assertEqual(sessions[ruling - 1]["purpose"], "review")
        self.assertEqual(sessions[ruling + 1]["purpose"], "implement")
        implements_before = [s for s in sessions[:ruling] if s["purpose"] == "implement"]
        self.assertEqual(len(implements_before), 5, "rounds 0..4 were worked before the ruling")

    def test_at_the_second_cap_the_planner_asks_not_the_system(self):
        d = self.store().open_decision("R-1")
        self.assertEqual((d["role"], d["raised_by"]), ("planner", "fake"))
        self.assertEqual(d["task_id"], "T-1")
        self.assertEqual(d["options"], ["继续", "按现状交付", "终止这个需求"])
        self.assertEqual(json.loads(d["effects"]), ["resume", "resume", "abort"])
        self.assertIn("WAITING FOR A PERSON", self.out)
        self.assertEqual(self.purposes()[-1], "ruling")

    def test_waiting_run_starts_no_agent(self):
        before = len(self.store().sessions())
        code, _ = self.run_fh()
        self.assertEqual(code, 3)
        self.assertEqual(len(self.store().sessions()), before)


class PickyReviewerAccepted(FlowCase):
    def build(self):
        picky_to_the_person(self)

    def test_the_person_takes_it_as_it_is_and_the_planner_carries_that_out(self):
        d = self.store().open_decision("R-1")
        code, out = self.cli("answer", d["id"], "1")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store().task("T-1")["status"], "noted", "D2: the answer does nothing by itself")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual([e["role"] for e in self.events("accept_as_is", ok=True)], ["planner"])
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(store.task("T-1")["status"], "merged")
        self.assertTrue([x for x in store.defects("T-1") if x["closed_by"] == "human"])
        self.assertEqual([x["id"] for x in store.defects("T-1") if x["status"] != "closed"], [])
        self.assertIn("raise ValueError", self.main_file("pager.py"))
        self.assertEqual(git(self.repo, "rev-parse", "main"), git(self.repo, "rev-parse", self.branch("T-1")))
        self.assertEqual(self.purposes()[-2:], ["ruling", "report"])


class PickyReviewerAborted(FlowCase):
    def build(self):
        picky_to_the_person(self)

    def test_answer_abort_ends_requirement_aborted_with_exit_0(self):
        d = self.store().open_decision("R-1")
        main_before = git(self.repo, "rev-parse", "main")
        self.assertEqual(self.cli("answer", d["id"], "2")[0], 0)
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "aborted")
        self.assertEqual(store.task("T-1")["status"], "aborted")
        self.assertEqual(git(self.repo, "rev-parse", "main"), main_before, "an aborted task is never merged")
        self.assertNotIn("pager.py", self.main_files())


class PlannerEscalatesAtRoundCap(FlowCase):
    """FH_RULING_MODE=escalate: at the first cap the planner itself asks a person. Its options are its own
    words and do nothing by themselves (D2); the task goes on waiting for the ruling, and the person's answer
    comes back to the planner, who carries it out: more rounds, or the work accepted as it is."""

    OPTIONS = ["继续", "按现状交付", "终止这个需求"]  # the planner's two, and the way out the system always adds

    def build(self):
        self.set_modes(FH_REVIEW_MODE="picky", FH_RULING_MODE="escalate")
        self.submit_and_approve()
        self.code, self.out = self.run_fh()

    def answer(self, option: str) -> None:
        d = self.store().open_decision("R-1")
        code, out = self.cli("answer", d["id"], str(d["options"].index(option)))
        self.assertEqual(code, 0, out)

    def test_planner_question_stops_the_run(self):
        self.assertEqual(self.code, 3, self.out)
        d = self.store().open_decision("R-1")
        self.assertEqual((d["raised_by"], d["role"]), ("fake", "planner"))
        self.assertEqual(d["task_id"], "T-1")
        self.assertEqual(d["options"], self.OPTIONS)
        task = self.store().task("T-1")
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "rework"))
        self.assertEqual(task["round_limit"], 4, "asking must not extend the rounds by itself")
        self.assertEqual(task["round"], 5)
        self.assertEqual(self.store().plan_changes("R-1"), [])
        self.assertIn("WAITING FOR A PERSON", self.out)

    def test_escalation_answered_with_abort_ends_aborted_and_run_exits_0(self):
        self.answer("终止这个需求")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "aborted")
        self.assertEqual(store.task("T-1")["status"], "aborted")
        self.assertIsNone(store.open_decision("R-1"))

    def test_the_person_says_go_on_and_the_planner_gives_two_rounds_then_asks_again(self):
        self.answer("继续")
        task = self.store().task("T-1")
        self.assertEqual((task["status"], task["round_limit"]), ("noted", 4), "the answer does nothing by itself")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.store().task("T-1")["round_limit"], 7, "the planner carried the answer out")
        self.assertEqual(self.purposes().count("ruling"), 3, "it asked, it carried the answer out, it asks again")
        d = self.store().open_decision("R-1")
        self.assertEqual(d["role"], "planner")
        self.assertEqual(d["options"], self.OPTIONS)
        self.assertEqual(self.store().task("T-1")["round"], 8)

    def test_the_person_takes_it_as_it_is_and_it_is_merged_and_delivered(self):
        self.answer("按现状交付")
        self.assertEqual(self.store().task("T-1")["status"], "noted")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(store.task("T-1")["status"], "merged")
        self.assertEqual([x["id"] for x in store.defects("T-1") if x["status"] != "closed"], [])


# --- the implementer does nothing ---------------------------------------------------------------

class LazyImplementer(FlowCase):
    def build(self):
        self.set_modes(FH_IMPL_MODE="lazy")
        self.submit_and_approve()
        self.code, self.out = self.run_fh()

    def test_two_sessions_with_no_progress_go_to_the_planner_and_the_second_time_to_a_person(self):
        self.assertEqual(self.code, 3, self.out)
        store = self.store()
        sessions = store.sessions("R-1")
        # D11: the planner decides first (one more try); when it stalls again, the store makes the planner ask.
        self.assertEqual([s["purpose"] for s in sessions],
                         ["converse", "plan", "implement", "implement", "ruling", "implement", "implement", "ruling"])
        self.assertEqual([s["progressed"] for s in sessions if s["purpose"] == "implement"], [0, 0, 0, 0])
        self.assertEqual([(n["author"], n["topic"], n["verdict"]) for n in store.memos("R-1")],
                         [("system", "stalled", "let_through"), ("system", "stalled", None)])
        d = store.open_decision("R-1")
        self.assertEqual((d["role"], d["task_id"]), ("planner", "T-1"))
        task = store.task("T-1")
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "in_progress"))
        self.assertEqual(len(store.decisions("R-1")), 1)

    def test_the_persons_answer_starts_the_count_again(self):
        d = self.store().open_decision("R-1")
        self.cli("answer", d["id"], "0")
        self.assertEqual(self.store().task("T-1")["status"], "noted")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        # After the answer the planner rules by itself once more, and asks only when the task stalls again.
        self.assertEqual(self.purposes().count("implement"), 8)
        self.assertEqual(len(self.store().decisions("R-1")), 2)

    def test_retry_with_an_honest_implementer_delivers(self):
        d = self.store().open_decision("R-1")
        self.cli("answer", d["id"], "0")
        os.environ["FH_IMPL_MODE"] = "honest"
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")


# --- two requirements ---------------------------------------------------------------------------

def is_ancestor(repo: str, a: str, b: str) -> bool:
    return subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", a, b]).returncode == 0


class TwoRequirements(FlowCase):
    SECOND = "第二个需求：同样的分页函数，再做一遍。"

    def test_in_sequence_each_gets_its_own_branch_and_both_end_on_main(self):
        self.submit_and_approve(rid="R-1")
        self.assertEqual(self.run_fh()[0], 0)
        self.assertFalse(os.path.exists(self.impl("T-1")), "T-1's worktree is removed once it is merged")
        first_tip = git(self.repo, "rev-parse", "main")
        self.submit_and_approve(self.SECOND, rid="R-2")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual([r["status"] for r in store.requirements()], ["delivered", "delivered"])
        self.assertEqual(store.current_task("R-1")["id"], "T-1")
        self.assertEqual(store.current_task("R-2")["id"], "T-2")
        b1, b2 = self.branch("T-1"), self.branch("T-2")
        self.assertEqual(self.branches(), sorted([b1, b2]))
        for branch in (b1, b2):
            self.assertTrue(is_ancestor(self.repo, branch, "main"), f"{branch} is not merged into main")
        self.assertTrue(is_ancestor(self.repo, first_tip, b2), "T-2 starts from main after T-1")
        subjects = git(self.repo, "log", "main", "--format=%s").splitlines()
        self.assertTrue(any(s.startswith("T-1 round") for s in subjects))
        self.assertTrue(any(s.startswith("T-2 round") for s in subjects))
        for change in store._all("SELECT * FROM changes WHERE task_id = 'T-2'"):
            self.assertTrue(is_ancestor(self.repo, change["sha"], b2))
            self.assertFalse(is_ancestor(self.repo, change["sha"], b1))
        for tid in ("T-1", "T-2"):
            self.assertFalse(os.path.exists(self.impl(tid)), f"{tid}'s worktree is still there")

    def test_submitted_together_both_wait_then_both_deliver(self):
        self.cli("submit", scenarios.REQUIREMENT)
        self.cli("submit", self.SECOND)
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual([r["status"] for r in self.store().requirements()], ["awaiting_approval"] * 2)
        self.cli("approve", "R-1")
        self.cli("approve", "R-2")
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertEqual([r["status"] for r in self.store().requirements()], ["delivered", "delivered"])
        for tid in ("T-1", "T-2"):
            self.assertTrue(is_ancestor(self.repo, self.branch(tid), "main"), tid)

    def test_first_waiting_for_a_person_keeps_its_uncommitted_work_while_the_second_delivers(self):
        self.store().set_config("harness.implementer", "fake:tests.test_flow:implementer_waits_on_t1")
        self.set_modes(FH_RULING_MODE="escalate")  # the planner puts the implementer's note to the person
        self.cli("submit", scenarios.REQUIREMENT)
        self.cli("submit", self.SECOND)
        self.assertEqual(self.run_fh()[0], 3)
        self.cli("approve", "R-1")
        self.cli("approve", "R-2")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        store = self.store()
        self.assertEqual([r["status"] for r in store.requirements()], ["approved", "delivered"])
        self.assertEqual(store.task("T-1")["status"], "noted")
        self.assertEqual(store.open_decision("R-1")["role"], "planner")
        # Each task worked in its own worktree; T-2's went away after its merge, T-1's is untouched.
        impl1 = self.impl("T-1")
        with open(os.path.join(impl1, "pager.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), WIP)
        with open(os.path.join(impl1, "scratch.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "my notes\n")
        self.assertEqual(git(impl1, "symbolic-ref", "--short", "HEAD"), self.branch("T-1"))
        self.assertEqual(git(self.repo, "rev-list", "--count", f"main..{self.branch('T-1')}"), "0",
                         "T-1 never submitted, so its branch has no commits of its own")
        self.assertFalse(os.path.exists(self.impl("T-2")))
        self.assertIn(os.path.realpath(impl1), [os.path.realpath(w) for w in self.worktrees()])
        self.assertEqual(self.main_file("pager.py"), (scenarios.GOOD + "# fixed D-1\n").strip(),
                         "T-2's work is on main, T-1's half-done file is not")
        # Running again while R-1 waits touches nothing of it.
        self.assertEqual(self.run_fh()[0], 3)
        with open(os.path.join(impl1, "pager.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), WIP)


# --- the scheduler's own safeguards ---------------------------------------------------------------

class SchedulerLock(FlowCase):
    def test_a_second_scheduler_on_the_same_home_exits_4(self):
        from freehands import scheduler
        self.cli("submit", scenarios.REQUIREMENT)
        fd = scheduler.hold_lock(scheduler.Paths(self.home))
        try:
            proc = subprocess.run([sys.executable, "-m", "freehands", "run"], cwd=self.tmp,
                                  env={**os.environ, "FREEHANDS_HOME": self.home},
                                  capture_output=True, text=True, timeout=120)
        finally:
            os.close(fd)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn(f"another scheduler is running on this home (pid {os.getpid()})", proc.stdout)
        self.assertEqual(self.purposes(), [], "the second scheduler must not start any session")
        self.assertEqual(self.store().requirement("R-1")["status"], "draft")
        # Once the lock is free, a run goes ahead.
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)

    def test_run_for_an_unknown_requirement_exits_1(self):
        self.cli("submit", scenarios.REQUIREMENT)
        code, out = self.cli("run", "R-9")
        self.assertEqual(code, 1, out)
        self.assertIn("no requirement R-9", out)
        self.assertEqual(self.purposes(), [])


class MergeBlocked(FlowCase):
    """The repository's own checkout is not fit to merge into: a person is asked, nothing crashes."""

    def assert_git_question(self, code: int, out: str) -> dict:
        self.assertEqual(code, 3, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("git failed:", out)
        self.assertIn("WAITING FOR A PERSON", out)
        store = self.store()
        d = store.open_decision("R-1")
        self.assertIsNotNone(d)
        self.assertTrue(d["question"].startswith("提交或合并代码时 git 出了问题"), d["question"])
        self.assertTrue(d["detail"], "the technical part goes to the detail, for the person only")
        self.assertEqual(d["options"], ["我已经处理好了，重试", "终止这个需求"])
        self.assertEqual(d["task_id"], "T-1")
        task = store.task("T-1")
        self.assertEqual((task["status"], task["resume_status"]), ("escalated", "accepted"))
        self.assertEqual(store.requirement("R-1")["status"], "approved")
        self.assertNotIn("pager.py", self.main_files())
        return d

    def deliver_after(self, d: dict) -> None:
        self.assertEqual(self.cli("answer", d["id"], "0")[0], 0)
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(store.task("T-1")["status"], "merged")
        self.assertIn("raise ValueError", self.main_file("pager.py"))
        self.assertEqual(self.purposes()[-1], "report")

    def test_dirty_tracked_file_in_the_checkout_becomes_a_question(self):
        self.submit_and_approve()
        path = os.path.join(self.repo, ".gitignore")
        with open(path, "a", encoding="utf-8") as f:
            f.write("my-local-edit\n")
        d = self.assert_git_question(*self.run_fh())
        self.assertIn("uncommitted changes", d["detail"])
        with open(path, encoding="utf-8") as f:
            self.assertIn("my-local-edit", f.read(), "the person's edit is left alone")
        # Running again before answering waits; it does not retry the merge behind the person's back.
        self.assertEqual(self.run_fh()[0], 3)
        git(self.repo, "checkout", "--", ".gitignore")
        self.deliver_after(d)

    def test_checkout_on_another_branch_becomes_a_question(self):
        self.submit_and_approve()
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        elsewhere = git(self.repo, "rev-parse", "elsewhere")
        d = self.assert_git_question(*self.run_fh())
        self.assertIn("not on `main`", d["detail"])
        self.assertEqual(git(self.repo, "symbolic-ref", "--short", "HEAD"), "elsewhere")
        self.assertEqual(git(self.repo, "rev-parse", "elsewhere"), elsewhere, "the other branch is not moved")
        git(self.repo, "checkout", "-q", "main")
        self.deliver_after(d)
        self.assertEqual(git(self.repo, "rev-parse", "elsewhere"), elsewhere)


class ImplementerSubmitsThenAsks(FlowCase):
    """Do first, then the planner rules (v0.12): an implementer that submits and leaves a note for the person.
    Before, its question voided the submission, and nothing was committed while the person decided. Now the
    work is committed, and stops before review until the planner has ruled, with the person's answer if it
    asked for one."""

    def build(self):
        self.store().set_config("harness.implementer", "fake:tests.test_flow:implementer_submits_then_asks")
        self.set_modes(FH_RULING_MODE="escalate")
        self.submit_and_approve()
        self.code, self.out = self.run_fh()

    def test_the_work_is_committed_and_stops_before_review_while_the_planner_asks(self):
        self.assertEqual(self.code, 3, self.out)
        self.assertNotIn("Traceback", self.out)
        self.assertIn("WAITING FOR A PERSON", self.out)
        store = self.store()
        d = store.open_decision("R-1")
        self.assertEqual((d["task_id"], d["role"]), ("T-1", "planner"), "the question is the planner's")
        task = store.task("T-1")
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "in_review"))
        self.assertIsNone(task["pending_submission"])
        (change,) = store._all("SELECT * FROM changes")
        (note,) = store.memos("R-1")
        self.assertEqual((note["kind"], note["change_id"]), ("person", change["id"]), "the change carries the note")
        self.assertEqual(self.purposes(), ["converse", "plan", "implement", "ruling"], "nobody reviewed it yet")

    def test_after_the_answer_the_planner_rules_and_only_then_is_it_reviewed(self):
        d = self.store().open_decision("R-1")
        self.assertEqual(self.cli("answer", d["id"], "0", "--note", "页码从 1 开始")[0], 0)
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertEqual(self.purposes()[:6], ["converse", "plan", "implement", "ruling", "ruling", "review"],
                         "the planner's second session carries the answer out, before any review")
        second = store.sessions("R-1")[3]
        reads = [e for e in store.events() if e["session"] == second["n"] and e["action"] == "get_task"]
        self.assertTrue(reads, "the planner's session read the task, where the note and the answer are")


# --- init ---------------------------------------------------------------------------------------

def make_project(path: str) -> None:
    """A user's repository with one commit, made without writing any identity into its config."""
    os.makedirs(path)
    git(path, "init", "-q", "-b", "main")
    with open(os.path.join(path, "README.md"), "w", encoding="utf-8") as f:
        f.write("a project\n")
    git(path, "add", "-A")
    git(path, "-c", "user.name=Someone", "-c", "user.email=someone@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", "first")


class ExistingRepo(FlowCase):
    """init --repo on a repository the user already has."""

    def init(self, **harness):
        self.project = os.path.join(self.tmp, "project")
        make_project(self.project)
        with open(os.path.join(self.project, ".git", "config"), encoding="utf-8") as f:
            self.config_before = f.read()
        code, out = self.cli("init", "--repo", self.project, "--planner", FAKE["planner"],
                             "--implementer", FAKE["implementer"], "--reviewer", FAKE["reviewer"],
                             "--researcher", FAKE["researcher"])
        self.assertEqual(code, 0, out)
        self.repo = self.store().config("repo")

    def local_config(self, cwd: str, key: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", cwd, "config", "--local", "--get", key], capture_output=True, text=True)

    def test_init_and_a_delivery_never_write_the_users_identity_into_the_repo_config(self):
        self.assertEqual(os.path.realpath(self.repo), os.path.realpath(self.project))
        self.assertEqual(self.store().config("main"), "main")
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertIn("raise ValueError", self.main_file("pager.py"))
        for key in ("user.name", "user.email"):
            self.assertEqual(self.local_config(self.repo, key).returncode, 1, key)
            self.assertEqual(self.local_config(os.path.join(self.home, "worktrees", "review"), key).returncode, 1, key)
        with open(os.path.join(self.project, ".git", "config"), encoding="utf-8") as f:
            config_after = f.read()
        self.assertNotIn("[user]", config_after)
        self.assertEqual(config_after, self.config_before, "the repository's config was changed")
        self.assertEqual(git(self.repo, "log", "-1", "--format=%an", f"main^{{/{gitops.TRAILER}}}"),
                         gitops.IDENTITY["GIT_AUTHOR_NAME"])
        self.assertEqual(git(self.repo, "log", "-1", "--format=%an", "main", "--", "README.md"), "Someone")


class InitRefusals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-init-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.project = os.path.join(self.tmp, "project")
        make_project(self.project)

    def init(self, home: str, *argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--home", home, "init", "--repo", self.project, "--planner", FAKE["planner"],
                             "--implementer", FAKE["implementer"], "--reviewer", FAKE["reviewer"], *argv])
        return code, out.getvalue() + err.getvalue()

    def test_init_refuses_a_detached_head(self):
        git(self.project, "checkout", "-q", "--detach")
        home = os.path.join(self.tmp, "home")
        code, out = self.init(home)
        self.assertEqual(code, 1, out)
        self.assertIn("detached HEAD", out)
        self.assertFalse(os.path.exists(os.path.join(home, "freehands.db")), "a refused init leaves no home")
        # Naming the branch to merge into is enough.
        code, out = self.init(home, "--main", "main")
        self.assertEqual(code, 0, out)
        store = Store(os.path.join(home, "freehands.db"))
        self.addCleanup(store.close)
        self.assertEqual(store.config("main"), "main")

    def test_init_refuses_a_missing_main_branch(self):
        home = os.path.join(self.tmp, "home")
        code, out = self.init(home, "--main", "trunk")
        self.assertEqual(code, 1, out)
        self.assertIn("no branch `trunk`", out)
        self.assertFalse(os.path.exists(os.path.join(home, "freehands.db")))


# --- gitops, directly ---------------------------------------------------------------------------

def commit_on(cwd: str, path: str, body: str, message: str) -> None:
    """Commit as FreeHands' test identity, whatever the machine's git config says."""
    with open(os.path.join(cwd, path), "w", encoding="utf-8") as f:
        f.write(body)
    gitops.git(cwd, "add", "--", path)
    gitops.git(cwd, *gitops.NO_HOOKS, "commit", "-q", "-m", message)


class GitopsIdempotency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-git-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "repo")
        self.home = os.path.join(self.tmp, "home")
        self.impl = gitops.impl_path(self.home, "T-1")
        self.review = os.path.join(self.home, "worktrees", "review")
        self.branch = gitops.branch_name("abc123", "T-1")
        gitops.init_repo(self.repo)
        gitops.ensure_review_tree(self.repo, self.review, "main")
        gitops.ensure_task_tree(self.repo, self.impl, self.branch, "main")

    def write(self, path: str, body: str, root: str | None = None) -> None:
        with open(os.path.join(root or self.impl, path), "w", encoding="utf-8") as f:
            f.write(body)

    def count(self, ref: str = "HEAD", cwd: str | None = None) -> int:
        return int(git(cwd or self.impl, "rev-list", "--count", ref))

    def owns(self, path: str) -> bool:
        return path in ("a.py",)

    def test_layout_and_names(self):
        self.assertEqual(self.impl, os.path.join(self.home, "worktrees", "impl-T-1"))
        self.assertEqual(self.branch, "freehands/abc123/T-1")
        self.assertEqual(git(self.impl, "symbolic-ref", "--short", "HEAD"), self.branch)
        self.assertEqual(git(self.repo, "rev-parse", self.branch), git(self.repo, "rev-parse", "main"))
        self.assertEqual(gitops.current_branch(self.review), "", "the review worktree is detached")
        self.assertEqual(gitops.current_branch(self.repo), "main")
        self.assertTrue(gitops.ok(self.repo, "rev-parse", "--verify", "main"))
        self.assertFalse(gitops.ok(self.repo, "rev-parse", "--verify", "--quiet", "no-such-branch"))

    def test_commit_submission_twice_returns_same_sha_without_second_commit(self):
        self.write("a.py", "x = 1\n")
        sha1, ignored1 = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        n = self.count()
        sha2, ignored2 = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        self.assertEqual(sha1, sha2)
        self.assertEqual(self.count(), n)
        self.assertIn(f"{gitops.TRAILER}: T-1.0.abcd", git(self.impl, "log", "-1", "--format=%B"))

    def test_commit_submission_repeat_reports_the_same_ignored_paths(self):
        # After a crash between commit and record_change, the recovered change should still say
        # which paths were left out; the design keeps them on the change.
        self.write("a.py", "x = 1\n")
        self.write("scratch.txt", "not ours\n")
        first = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        again = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        self.assertEqual(first[1], ["scratch.txt"])
        self.assertEqual(again, first)

    def test_commit_submission_commits_only_owned_files(self):
        self.write("a.py", "x = 1\n")
        self.write("scratch.txt", "not ours\n")
        sha, ignored = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        self.assertEqual(ignored, ["scratch.txt"])
        self.assertEqual(git(self.impl, "show", "--name-only", "--format=", sha).splitlines(), ["a.py"])
        self.assertTrue(os.path.exists(os.path.join(self.impl, "scratch.txt")), "ignored work is left in place")

    def test_commit_submission_commits_as_freehands_and_writes_no_config(self):
        self.write("a.py", "x = 1\n")
        sha, _ = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        self.assertEqual(git(self.impl, "log", "-1", "--format=%an|%ae|%cn|%ce", sha),
                         "|".join(gitops.IDENTITY[k] for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                                                "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")))
        for cwd in (self.repo, self.impl):
            got = subprocess.run(["git", "-C", cwd, "config", "--local", "--get", "user.name"], capture_output=True)
            self.assertEqual(got.returncode, 1, cwd)

    def test_a_new_submission_id_makes_a_new_commit(self):
        self.write("a.py", "x = 1\n")
        sha1, _ = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        self.write("a.py", "x = 2\n")
        sha2, _ = gitops.commit_submission(self.impl, self.owns, "T-1 round 1: a", "T-1.1.ef01")
        self.assertNotEqual(sha1, sha2)
        self.assertEqual(git(self.impl, "rev-parse", "HEAD~1"), sha1)

    def test_ensure_merged_twice_is_harmless(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        tip1 = gitops.ensure_merged(self.repo, self.branch, "main")
        n = self.count("main", self.repo)
        tip2 = gitops.ensure_merged(self.repo, self.branch, "main")
        self.assertEqual(tip1, tip2)
        self.assertEqual(self.count("main", self.repo), n)
        self.assertEqual(git(self.repo, "rev-parse", "main"), git(self.repo, "rev-parse", self.branch))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        with open(os.path.join(self.repo, "a.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "x = 1\n")

    def test_ensure_merged_when_main_moved_on_makes_a_merge_commit_once(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        commit_on(self.repo, "other.py", "y = 1\n", "someone else on main")
        tip1 = gitops.ensure_merged(self.repo, self.branch, "main")
        tip2 = gitops.ensure_merged(self.repo, self.branch, "main")
        self.assertEqual(tip1, tip2)
        self.assertEqual(len(git(self.repo, "rev-list", "--parents", "-n", "1", "main").split()), 3, "a merge commit")

    def test_ensure_merged_refuses_a_checkout_on_another_branch(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        main_before = git(self.repo, "rev-parse", "main")
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        with self.assertRaises(gitops.GitError) as caught:
            gitops.ensure_merged(self.repo, self.branch, "main")
        self.assertIn("not on `main`", str(caught.exception))
        self.assertEqual(git(self.repo, "rev-parse", "main"), main_before)
        self.assertEqual(gitops.current_branch(self.repo), "elsewhere")

    def test_ensure_merged_refuses_uncommitted_tracked_changes_and_keeps_them(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        main_before = git(self.repo, "rev-parse", "main")
        self.write(".gitignore", "edited by the user\n", root=self.repo)
        with self.assertRaises(gitops.GitError) as caught:
            gitops.ensure_merged(self.repo, self.branch, "main")
        self.assertIn("uncommitted changes", str(caught.exception))
        self.assertEqual(git(self.repo, "rev-parse", "main"), main_before)
        with open(os.path.join(self.repo, ".gitignore"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "edited by the user\n")

    def test_ensure_merged_untracked_files_do_not_block(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        self.write("notes.txt", "mine\n", root=self.repo)
        gitops.ensure_merged(self.repo, self.branch, "main")
        self.assertEqual(git(self.repo, "rev-parse", "main"), git(self.repo, "rev-parse", self.branch))
        self.assertTrue(os.path.exists(os.path.join(self.repo, "notes.txt")))

    def test_ensure_merged_never_aborts_the_users_unfinished_merge(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        git(self.repo, "checkout", "-q", "-b", "side")
        commit_on(self.repo, "b.py", "side\n", "side")
        git(self.repo, "checkout", "-q", "main")
        commit_on(self.repo, "b.py", "main\n", "main")
        gitops.git(self.repo, *gitops.NO_HOOKS, "merge", "-q", "side", check=False)  # conflicts, left half done
        gitdir = git(self.repo, "rev-parse", "--absolute-git-dir")
        self.assertTrue(os.path.exists(os.path.join(gitdir, "MERGE_HEAD")))
        with self.assertRaises(gitops.GitError):
            gitops.ensure_merged(self.repo, self.branch, "main")
        self.assertTrue(os.path.exists(os.path.join(gitdir, "MERGE_HEAD")), "the user's merge was aborted")

    def test_ensure_merged_conflict_undoes_only_its_own_attempt(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        commit_on(self.repo, "a.py", "x = 9\n", "someone else wrote a.py")
        main_before = git(self.repo, "rev-parse", "main")
        with self.assertRaises(gitops.GitError) as caught:
            gitops.ensure_merged(self.repo, self.branch, "main")
        self.assertIn("conflicts", str(caught.exception))
        gitdir = git(self.repo, "rev-parse", "--absolute-git-dir")
        self.assertFalse(os.path.exists(os.path.join(gitdir, "MERGE_HEAD")))
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertEqual(git(self.repo, "rev-parse", "main"), main_before)

    def test_ensure_task_tree_keeps_uncommitted_work_on_the_same_branch(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        head = git(self.impl, "rev-parse", "HEAD")
        self.write("a.py", "x = 2  # half done\n")
        self.write("new_file.py", "z = 3\n")
        gitops.ensure_task_tree(self.repo, self.impl, self.branch, "main")
        with open(os.path.join(self.impl, "a.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "x = 2  # half done\n")
        self.assertTrue(os.path.exists(os.path.join(self.impl, "new_file.py")))
        self.assertEqual(git(self.impl, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.impl, "symbolic-ref", "--short", "HEAD"), self.branch)

    def test_ensure_task_tree_twice_does_not_move_the_branch(self):
        self.write("a.py", "x = 1\n")
        sha, _ = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        commit_on(self.repo, "other.py", "y = 1\n", "main moved on")
        gitops.ensure_task_tree(self.repo, self.impl, self.branch, "main")
        self.assertEqual(git(self.repo, "rev-parse", self.branch), sha)

    def test_a_new_task_gets_its_own_worktree_from_main_and_the_old_one_is_untouched(self):
        self.write("a.py", "x = 1\n")
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        self.write("wip.txt", "keep me\n")
        impl2, branch2 = gitops.impl_path(self.home, "T-2"), gitops.branch_name("abc123", "T-2")
        gitops.ensure_task_tree(self.repo, impl2, branch2, "main")
        self.assertNotEqual(impl2, self.impl)
        self.assertEqual(git(impl2, "symbolic-ref", "--short", "HEAD"), branch2)
        self.assertEqual(git(self.repo, "rev-parse", branch2), git(self.repo, "rev-parse", "main"))
        self.assertFalse(os.path.exists(os.path.join(impl2, "a.py")))
        self.assertEqual(git(self.impl, "symbolic-ref", "--short", "HEAD"), self.branch)
        with open(os.path.join(self.impl, "wip.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "keep me\n")

    def test_ensure_task_tree_refuses_a_worktree_moved_to_another_branch(self):
        git(self.impl, "checkout", "-q", "-b", "someone-elses")
        with self.assertRaises(gitops.GitError):
            gitops.ensure_task_tree(self.repo, self.impl, self.branch, "main")
        self.assertEqual(gitops.current_branch(self.impl), "someone-elses", "the worktree is not switched back")

    def test_ensure_review_tree_twice_is_harmless(self):
        self.write("wip.txt", "keep me\n")
        sha = git(self.review, "rev-parse", "HEAD")
        gitops.ensure_review_tree(self.repo, self.review, "main")
        self.assertEqual(git(self.review, "rev-parse", "HEAD"), sha)
        self.assertTrue(os.path.exists(os.path.join(self.impl, "wip.txt")))
        self.assertEqual(git(self.impl, "symbolic-ref", "--short", "HEAD"), self.branch)

    def test_remove_task_tree_removes_it_keeps_the_branch_and_is_idempotent(self):
        self.write("a.py", "x = 1\n")
        sha, _ = gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        gitops.remove_task_tree(self.repo, self.impl)
        self.assertFalse(os.path.exists(self.impl))
        self.assertNotIn("impl-T-1", git(self.repo, "worktree", "list"))
        self.assertEqual(git(self.repo, "rev-parse", self.branch), sha, "the branch outlives its worktree")
        gitops.remove_task_tree(self.repo, self.impl)  # again: nothing to do, no error

    def test_clear_stale_lock_removes_a_left_over_index_lock(self):
        lock = os.path.join(git(self.impl, "rev-parse", "--absolute-git-dir"), "index.lock")
        open(lock, "w").close()
        self.write("a.py", "x = 1\n")
        with self.assertRaises(gitops.GitError):
            gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        gitops.clear_stale_lock(self.impl)
        self.assertFalse(os.path.exists(lock))
        gitops.commit_submission(self.impl, self.owns, "T-1 round 0: a", "T-1.0.abcd")
        gitops.clear_stale_lock(os.path.join(self.tmp, "no-such-worktree"))  # a missing worktree is fine


if __name__ == "__main__":
    unittest.main()
