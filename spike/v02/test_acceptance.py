"""Direction 3 prototype (acceptance.py), with the fake harness and no model: every session is a real subprocess
(the fake harness plus the prototype's MCP server), the agents are acceptance_agents.py, the command line runs
in-process with the prototype's `accept` and `rework` commands, and git is a real temporary repository.

    Accept           report -> awaiting acceptance -> the person accepts -> delivered (terminal)
    SendBack         the person's words, verbatim -> one check of source human, defects by the planner -> the
                     integration task reworks through the existing loop -> second merge into main -> new report
                     -> awaiting again -> accept
    NewRequirement   words that ask for something new: a new requirement, verbatim, planned and approved like any
    Rules            who may do what, the frozen checks, quotes, the send-back limit
    Queue            awaiting holds its files: a requirement on other files goes on and moves main; one on the
                     same files waits; rework after main moved; silence is not acceptance
    AutoAccept       the opt-in policy for silence
    Conflict*        the hold switched off: without bringing main in first, the second merge conflicts; with it,
                     no conflict, but the rework builds on the other requirement's code
    SoftResetTrap    why bringing main in must be registered as a change

Run:  python3 -m unittest spike/v02/test_acceptance.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import shutil
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for p in (ROOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import acceptance  # noqa: E402
from acceptance import AWAITING, AcceptanceStore, interventions  # noqa: E402
from freehands import gitops  # noqa: E402
from freehands.store import RuleError  # noqa: E402
from freehands.web import timeline  # noqa: E402
from tests.test_flow import FlowCase, git  # noqa: E402

acceptance.install()
M = "fake:acceptance_agents:"
SYS = ("scheduler", "system")
NOTE = "跨午夜之后页面上的数字还是昨天的，应该清零"
NEW = "能不能再加一个每周统计？这是个新需求"


class Flow(FlowCase):
    def init(self, **harness):
        super().init(planner=M + "planner", implementer=M + "implementer", reviewer=M + "reviewer")

    def astore(self) -> AcceptanceStore:
        store = AcceptanceStore(os.path.join(self.home, "freehands.db"))
        getattr(self, "_closer", self.addCleanup)(store.close)
        return store

    def ok(self, *argv) -> str:
        code, out = self.cli(*argv)
        self.assertEqual(code, 0, out)
        return out

    def run_to(self, code: int) -> str:
        got, out = self.run_fh()
        self.assertEqual(got, code, out)
        return out

    def deliver(self, text="做一个小东西", rid="R-1") -> str:
        self.ok("submit", text)
        self.run_to(3)
        self.ok("approve", rid)
        out = self.run_to(3)
        self.assertEqual(self.astore().requirement(rid)["status"], AWAITING, out)
        return out

    def worktrees(self) -> list[str]:
        return [line.split()[1] for line in git(self.repo, "worktree", "list", "--porcelain").splitlines()
                if line.startswith("worktree ")]

    def events_of(self, rid: str) -> list[str]:
        return [e["action"] for e in self.astore().events() if e["ok"] and json.loads(e["detail"]).get("requirement") == rid
                and e["action"] not in ("get_task", "get_requirement", "begin_session", "end_session",
                                        "set_session_process", "revoke_sessions")]


class Accept(Flow):
    SHARED = True

    def build(self):
        self.first = self.deliver()
        s = self.astore()
        self.at_awaiting = {"trees": self.worktrees(), "composer": timeline.composer(s, "R-1", False),
                            "branches": git(self.repo, "branch", "--format=%(refname:short)").splitlines(),
                            "main": git(self.repo, "rev-parse", "main"),
                            "req_branch": git(self.repo, "rev-parse", "freehands/" + s.config("home_id") + "/R-1")}
        self.accept_out = self.ok("accept", "R-1")
        self.code, self.out = self.run_fh()

    def test_the_report_waits_for_the_person_and_main_already_has_the_work(self):
        self.assertIn("WAITING FOR A PERSON — R-1 is delivered", self.first)
        self.assertIn("freehands accept R-1", self.first)
        self.assertEqual(self.at_awaiting["main"], self.at_awaiting["req_branch"])  # merged before the report
        self.assertLessEqual({"core.py", "app.py"}, set(self.main_files()))

    def test_while_it_waits_its_worktrees_are_gone_and_its_branches_kept(self):
        names = [os.path.basename(t) for t in self.at_awaiting["trees"]]
        self.assertEqual(names[1:], ["review"], names)  # only init's worktrees/review is left
        # R-1, T-1, T-2; the integration task T-3 works on R-1's branch and has none of its own
        self.assertEqual(len([b for b in self.at_awaiting["branches"] if b.startswith("freehands/")]), 3)

    def test_accepting_ends_it(self):
        self.assertEqual(self.code, 0, self.out)
        self.assertEqual(self.astore().requirement("R-1")["status"], "delivered")
        self.assertEqual(self.at_awaiting["composer"]["mode"], "accept")
        self.assertEqual(timeline.composer(self.astore(), "R-1", False)["mode"], "done")

    def test_g1_counts_acceptance_as_planned(self):
        g = interventions(self.astore(), "R-1")
        self.assertEqual(g["planned"], {"submit_requirement": 1, "approve_plan": 1, "accept_delivery": 1})
        self.assertEqual(g["unplanned"], 0)


class SendBack(Flow):
    SHARED = True

    def build(self):
        os.environ["FH_ACC_REVIEW_DEFECT"] = "1"  # one ordinary rework round before the first report
        self.deliver()
        s = self.astore()
        self.integ = next(t for t in s._active_tasks("R-1") if t["kind"] == "integration")
        self.before = {"main": git(self.repo, "rev-parse", "main"), "checks": s.checks(self.integ["id"]),
                       "planner_checks": s._one("SELECT COUNT(*) AS n FROM checks WHERE source = 'planner'")["n"],
                       "sessions": len(s.sessions("R-1"))}
        self.sent = self.ok("rework", "R-1", "--note", NOTE)
        self.second = self.run_to(3)
        s = self.astore()
        self.after_task = s.task(self.integ["id"])
        self.composer = timeline.composer(s, "R-1", False)
        self.talk = timeline.conversation(s, "R-1")
        self.ok("accept", "R-1")
        self.code, self.out = self.run_fh()

    def test_the_words_are_stored_verbatim_as_the_persons(self):
        s = self.astore()
        notes = [n for n in s.notes("R-1") if n["kind"] == "rework"]
        self.assertEqual([n["text"] for n in notes], [NOTE])
        self.assertIn(NOTE, s._human_words("R-1"))  # quotable by a ruling, like every person's text

    def test_frozen_checks_the_person_check_is_their_words_and_the_planner_wrote_none(self):
        s = self.astore()
        added = [c for c in s.checks(self.integ["id"]) if c["id"] not in {x["id"] for x in self.before["checks"]}]
        self.assertEqual([(c["text"], c["source"]) for c in added], [(NOTE, "human")])
        self.assertEqual(s._one("SELECT COUNT(*) AS n FROM checks WHERE source = 'planner'")["n"],
                         self.before["planner_checks"])
        fb = s.feedback("R-1")[0]
        filed = json.loads(fb["defects"])
        self.assertEqual([s.defects(self.integ["id"])[-1]["check_id"]], [added[0]["id"]])
        self.assertEqual(len(filed), 1)

    def test_the_integration_task_reworks_through_the_existing_loop(self):
        self.assertEqual(self.integ["status"], "merged")
        self.assertEqual(self.after_task["status"], "merged")
        self.assertEqual(self.after_task["round"], self.integ["round"] + 1)
        self.assertEqual(self.after_task["round_limit"], self.integ["round"] + 1 + 2)
        purposes = [x["purpose"] for x in self.astore().sessions("R-1")][self.before["sessions"]:]
        self.assertEqual(purposes, ["intake", "implement", "review", "report"])
        acts = self.events_of("R-1")
        tail = acts[acts.index("send_back"):]
        self.assertEqual(tail[:3], ["send_back", "record_refresh", "file_feedback"])
        for a in ("submit_change", "record_change", "verify_fix", "finish_review", "merge", "write_report",
                  "accept_delivery"):
            self.assertIn(a, tail)

    def test_the_second_merge_reaches_main(self):
        s = self.astore()
        self.assertNotEqual(git(self.repo, "rev-parse", "main"), self.before["main"])
        last = s.defects(self.integ["id"])[-1]["id"]
        self.assertIn(f"# fixed {last}", self.main_file("app.py"))
        self.assertEqual(git(self.repo, "rev-parse", "main"),
                         git(self.repo, "rev-parse", f"freehands/{s.config('home_id')}/R-1"))  # fast-forward
        ch = s.latest_change(self.integ["id"])
        self.assertEqual(json.loads(ch["ignored"]), [])

    def test_a_new_report_and_awaiting_again_then_accept(self):
        self.assertIn("WAITING FOR A PERSON — R-1 is delivered (report 2)", self.second)
        self.assertEqual(self.composer, {"mode": "accept", "left": 2})
        kinds = [i["kind"] for i in self.talk]
        self.assertEqual(kinds.count("report"), 2)
        rework = [i for i in self.talk if i["kind"] == "rework"]
        self.assertEqual([(i["who"], i["text"]) for i in rework], [("human", NOTE)])
        self.assertLess(kinds.index("rework"), len(kinds) - 1 - kinds[::-1].index("report"))
        self.assertEqual(self.code, 0, self.out)
        self.assertEqual(self.astore().requirement("R-1")["status"], "delivered")

    def test_g1(self):
        g = interventions(self.astore(), "R-1")
        self.assertEqual(g["planned"], {"submit_requirement": 1, "approve_plan": 1, "send_back": 1,
                                        "accept_delivery": 1})
        self.assertEqual((g["unplanned"], g["send_backs"]), (0, 1))


class NewRequirement(Flow):
    SHARED = True

    def build(self):
        self.deliver()
        self.ok("rework", "R-1", "--note", NEW)
        self.out = self.run_to(3)  # R-1 waits for acceptance again, R-2's plan waits for approval

    def test_the_words_become_a_new_requirement_verbatim(self):
        s = self.astore()
        self.assertEqual(s.requirement("R-2")["text"], NEW)
        self.assertEqual(s.requirement("R-2")["status"], "awaiting_approval")  # the plan is confirmed, as any
        self.assertEqual(s.feedback("R-1")[0]["status"], "split")

    def test_the_old_one_waits_again_unchanged(self):
        s = self.astore()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING)
        integ = next(t for t in s._active_tasks("R-1") if t["kind"] == "integration")
        self.assertEqual((integ["status"], integ["round"]), ("merged", 0))
        self.assertEqual(s.send_backs_left("R-1"), 3)  # a split does not use up a send-back

    def test_the_new_one_carries_the_old_ones_context(self):
        s = self.astore()
        view = s.act(*SYS, "get_requirement", requirement_id="R-2")
        self.assertEqual(view["follows"]["id"], "R-1")
        self.assertEqual(view["follows"]["text"], "做一个小东西")
        talk = timeline.conversation(s, "R-2")
        self.assertEqual((talk[0]["kind"], talk[0]["who"], talk[0]["text"]), ("requirement", "human", NEW))
        self.assertTrue(any(i["kind"] == "notice" and "R-2" in i["text"] for i in timeline.conversation(s, "R-1")))


class Rules(Flow):
    """The new actions' rules, called directly: a session token as the scheduler would issue it."""

    def build(self):
        self.deliver()
        self.s = self.astore()
        self.integ = next(t for t in self.s._active_tasks("R-1") if t["kind"] == "integration")

    def session(self, role="planner", purpose="intake") -> str:
        return self.s.act(*SYS, "begin_session", requirement_id="R-1", task_id=self.integ["id"], agent="fake",
                          role=role, purpose=purpose)["token"]

    def test_only_the_person_accepts_or_sends_back(self):
        token = self.session()
        for action, args in (("accept_delivery", {}), ("send_back", {"text": "x"})):
            with self.assertRaises(RuleError):
                self.s.act_session(token, action, **args)

    def test_no_feedback_no_intake_and_an_empty_send_back_is_refused(self):
        with self.assertRaisesRegex(RuleError, "no words"):
            self.s.act_session(self.session(), "split_feedback", reason="x")
        with self.assertRaisesRegex(RuleError, "say what is wrong"):
            self.s.act("human", "human", "send_back", requirement_id="R-1", text="  ")

    def test_intake_rules(self):
        self.s.act("human", "human", "send_back", requirement_id="R-1", text=NOTE)
        token = self.session()
        good = {"check_id": "person", "file": "app.py", "summary": "s", "quote": NOTE[:8]}
        for bad, why in (({"check_id": "C-99"}, "frozen"), ({"quote": "页面上的数字是今天的"}, "copied exactly"),
                         ({"file": "README.md"}, "split_feedback")):
            with self.assertRaisesRegex(RuleError, why):
                self.s.act_session(token, "file_feedback", defects=[{**good, **bad}])
        with self.assertRaises(RuleError):  # a reviewer cannot file the person's words
            self.s.act_session(self.session("reviewer", "review"), "file_feedback", defects=[good])
        with self.assertRaisesRegex(RuleError, "not taken in"):
            self.s.act_session(self.session("planner", "report"), "write_report", text="again")
        existing = self.s.checks(self.integ["id"])[0]["id"] if self.s.checks(self.integ["id"]) else \
            self.s._checks_of(self.integ)[0]["id"]
        token = self.session()  # the sessions begun above on the same task revoked the first token
        made = self.s.act_session(token, "file_feedback", defects=[good, {**good, "check_id": existing}])
        self.assertEqual(len(made["defects"]), 2)
        with self.assertRaisesRegex(RuleError, "no words"):  # taken in once
            self.s.act_session(token, "file_feedback", defects=[good])

    def test_the_send_back_limit(self):
        self.s.set_config("acceptance.max_send_backs", "1")
        self.s.act("human", "human", "send_back", requirement_id="R-1", text=NOTE)
        self.s.act_session(self.session(), "file_feedback",
                           defects=[{"check_id": "person", "file": "app.py", "summary": "s", "quote": NOTE[:8]}])
        self.s.db.execute("UPDATE requirements SET status = ? WHERE id = 'R-1'", (AWAITING,))  # as if reworked
        code, out = self.cli("rework", "R-1", "--note", "还有一处")
        self.assertEqual(code, 2, out)
        self.assertIn("submit what you wrote as a new requirement", out)
        self.assertEqual(self.cli("accept", "R-1")[0], 0)


class Queue(Flow):
    """R-1 (core.py, app.py) waits for acceptance; R-2 owns other.py, R-3 owns app.py."""
    SHARED = True

    def build(self):
        self.deliver()
        self.ok("submit", "另一件事 [files: other.py]")
        self.ok("submit", "改一下界面 [files: app.py]")
        self.run_to(3)
        self.ok("approve", "R-2")
        self.ok("approve", "R-3")
        self.held = self.run_to(3)
        s = self.astore()
        self.state1 = {r["id"]: r["status"] for r in s.requirements()}
        self.r3_tasks = [t["status"] for t in s._active_tasks("R-3")]
        s.db.execute("UPDATE events SET ts = ts - 30 * 86400 WHERE action = 'write_report'")  # a month of silence
        self.silent = self.run_to(3)
        self.state2 = {r["id"]: r["status"] for r in self.astore().requirements()}
        self.ok("accept", "R-2")
        self.main_before = git(self.repo, "rev-parse", "main")
        self.ok("rework", "R-1", "--note", NOTE)
        self.reworked = self.run_to(3)
        s = self.astore()
        self.state3 = {r["id"]: r["status"] for r in s.requirements()}
        self.r1_changes = s._all("SELECT c.* FROM changes c JOIN tasks t ON t.id = c.task_id WHERE "
                                 "t.requirement_id = 'R-1' AND t.kind = 'integration' ORDER BY c.id")
        self.ok("accept", "R-1")
        self.last = self.run_to(3)  # R-3 now runs, and waits for its own acceptance

    def test_a_requirement_on_other_files_goes_on(self):
        self.assertEqual(self.state1["R-2"], AWAITING)
        self.assertIn("other.py", self.main_files())

    def test_one_on_the_same_files_waits_for_the_persons_answer(self):
        self.assertEqual(self.state1["R-3"], "approved")
        self.assertEqual(self.r3_tasks, ["todo"])
        self.assertIn("R-3 waits for you to accept R-1 or send it back", self.held)

    def test_silence_accepts_nothing(self):
        self.assertEqual(self.state2, self.state1)

    def test_rework_after_main_moved_brings_main_in_first(self):
        self.assertIn("brought up to main", self.reworked)
        refresh = [c for c in self.r1_changes if c["author"] == "system" and c["summary"].startswith("main merged")]
        self.assertEqual(len(refresh), 1)
        parents = git(self.repo, "rev-list", "--parents", "-n", "1", refresh[0]["sha"]).split()[1:]
        self.assertIn(self.main_before, parents)  # the refresh is a merge of the main the person looked at
        last = self.r1_changes[-1]
        self.assertEqual(json.loads(last["ignored"]), [])
        self.assertEqual(self.state3["R-3"], "approved")  # still held: R-1 waits for acceptance again

    def test_after_acceptance_the_held_one_starts_from_main_with_the_rework(self):
        s = self.astore()
        self.assertEqual(s.requirement("R-3")["status"], AWAITING)
        r3 = f"freehands/{s.config('home_id')}/R-3"
        fix = self.r1_changes[-1]["sha"]
        self.assertEqual(subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", fix, r3]).returncode, 0)


class AutoAccept(Flow):
    def build(self):
        self.store().set_config("acceptance.auto_accept_s", "0")
        self.ok("submit", "做一个小东西")
        self.run_to(3)
        self.ok("approve", "R-1")
        self.code, self.out = self.run_fh()

    def test_opt_in_silence_accepts_as_the_system(self):
        self.assertEqual(self.code, 0, self.out)
        self.assertIn("accepted on the person's behalf", self.out)
        s = self.astore()
        self.assertEqual(s.requirement("R-1")["status"], "delivered")
        roles = [e["role"] for e in s.events() if e["action"] == "accept_delivery" and e["ok"]]
        self.assertEqual(roles, ["system"])
        self.assertNotIn("accept_delivery", interventions(s, "R-1")["planned"])


class ConflictWithoutHold(Flow):
    """The hold switched off, and the rework done on the branch as delivered (no bringing main in)."""

    def build(self):
        s = self.store()
        s.set_config("acceptance.hold", "0")
        s.set_config("acceptance.refresh", "0")
        self.deliver()
        self.ok("submit", "改一下界面 [files: app.py]")
        self.run_to(3)
        self.ok("approve", "R-2")
        self.run_to(3)
        self.ok("accept", "R-2")
        self.ok("rework", "R-1", "--note", NOTE)
        self.code, self.out = self.run_fh()

    def test_the_second_merge_conflicts_and_a_person_is_asked(self):
        self.assertEqual(self.code, 3, self.out)
        self.assertIn("merging", self.out)
        self.assertIn("conflicts", self.out)
        d = self.astore().open_decision("R-1")
        self.assertIn("git", d["question"])
        self.assertIn("app.py", d["detail"])


class ConflictRefreshed(Flow):
    """The hold switched off, main brought in before rework: no conflict, but R-1's rework now holds R-2's code."""

    def build(self):
        self.store().set_config("acceptance.hold", "0")
        self.deliver()
        self.ok("submit", "改一下界面 [files: app.py]")
        self.run_to(3)
        self.ok("approve", "R-2")
        self.run_to(3)
        self.ok("accept", "R-2")
        self.ok("rework", "R-1", "--note", NOTE)
        self.code, self.out = self.run_fh()

    def test_no_conflict_but_the_rework_built_on_the_other_requirements_file(self):
        self.assertEqual(self.code, 3, self.out)
        self.assertEqual(self.astore().requirement("R-1")["status"], AWAITING)
        app = self.main_file("app.py")
        r2_task = self.astore()._active_tasks("R-2")[0]["id"]
        self.assertTrue(app.startswith(f"# {r2_task} done"), app)  # R-1's fix sits on R-2's rewrite of the file
        self.assertIn("# fixed", app)


def write(path: str, text: str, mode: str = "w") -> None:
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)


class SoftResetTrap(unittest.TestCase):
    """commit_submission resets the branch to `base`, the latest recorded change. If main is merged into the
    requirement branch but not recorded as a change, the next commit drops that merge and lists main's new files
    as ignored."""

    def test_unrecorded_refresh_is_undone_by_the_next_commit(self):
        tmp = tempfile.mkdtemp(prefix="fh-trap-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        repo = os.path.join(tmp, "repo")
        gitops.init_repo(repo)
        env = ("-c", "user.name=t", "-c", "user.email=t@t")
        write(os.path.join(repo, "app.py"), "v1\n")
        git(repo, "add", "-A")
        git(repo, *env, "commit", "-q", "-m", "R-1 delivered")
        delivered = git(repo, "rev-parse", "HEAD")
        git(repo, "branch", "req")
        write(os.path.join(repo, "other.py"), "R-2\n")
        git(repo, "add", "other.py")
        git(repo, *env, "commit", "-q", "-m", "R-2 merged into main")
        tree = os.path.join(tmp, "wt")
        git(repo, "worktree", "add", "-q", tree, "req")
        tip = gitops.merge_into(tree, "main", "bring main in")
        results = {}
        for label, base in (("unrecorded", delivered), ("recorded", tip)):
            git(tree, "reset", "-q", "--hard", tip)
            write(os.path.join(tree, "app.py"), "fix\n", "a")
            sha, ignored = gitops.commit_submission(tree, lambda p: p == "app.py", "rework", f"s-{label}", base)
            results[label] = (ignored, git(tree, "rev-list", "--parents", "-n", "1", sha).split()[1:])
        self.assertEqual(results["unrecorded"][0], ["other.py"])
        self.assertEqual(results["unrecorded"][1], [delivered])  # the merge of main is gone from the branch
        self.assertEqual(results["recorded"], ([], [tip]))


if __name__ == "__main__":
    unittest.main()
