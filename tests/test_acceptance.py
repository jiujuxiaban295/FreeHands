"""Direction 3 (design 5.9, 7.3, 7.6; milestone M8), with the fake harness and no model.

    Accept          report -> awaiting acceptance -> the person accepts -> delivered; worktrees gone while it waits
    SendBack        the person's words, verbatim -> one check of source human, defects by the planner that quote
                    them -> the integration task reworks through the existing loop -> main -> a second report,
                    every report kept -> accept
    NewRequirement  the planner only proposes; the person chooses a new requirement (verbatim, with the old one's
                    context) or rework here (C5)
    GiveUp          stopping a requirement delivered before accepts the last delivery (C7)
    Outside         a file outside the plan is added to the work (C6); a contradicted check is voided by quote (C12)
    PersonDefects   defects from the person's words cannot be disputed or dismissed by a ruling
    Rules           who may accept and send back; v0.1's single task ends at delivery (C10); auto-accept is opt-in
    Reply           the person answers a delivery without saying whether they accept it (the terminal page): the
                    planner reads the words and either ends the requirement for them or files what they ask for
    Conflict        two requirements on one file at once (the gate is off by default, C14): main is merged into the
                    second's branch in its own worktree, an implementer resolves it, it is reviewed again, and main
                    only fast-forwards; markers left or a resolver giving up asks a person; `gate on` restores
                    the wait

Run:  python3 -m unittest tests.test_acceptance -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands.store import AWAITING, RuleError  # noqa: E402
from tests import scenarios  # noqa: E402
from tests.test_flow import FlowCase, git  # noqa: E402

M = "fake:tests.test_acceptance:"
SYS = ("scheduler", "system")
NOTE = "跨午夜之后页面上的数字还是昨天的，应该清零"
NEW = "能不能再加一个每周统计？这是个新需求"


# --- scripted agents ----------------------------------------------------------------------------

def files_of(text: str) -> list[str]:
    m = re.search(r"\[files:\s*([^\]]+)\]", text)
    return [f.strip() for f in m.group(1).split(",")] if m else ["core.py", "app.py"]


def planner(agent) -> str:
    if agent.purpose == "plan":
        req = agent.call("get_requirement")
        files = files_of(req["requirement"]["text"]) if "follows" not in req else ["weekly.py"]
        parts = [{"name": f"p{i}", "title": f"部分 {f}", "spec": f"Write {f}.", "files": [f],
                  "checks": [f"{f} exists.", f"{f} says done."], "depends_on": [f"p{i - 1}"] if i else [],
                  "review_first": False} for i, f in enumerate(files)]
        agent.call("create_plan", summary="一步一步写好，整体检查一遍再交给你。", tasks=parts)
        return str(len(parts))
    if agent.purpose == "intake":
        req = agent.call("get_requirement")
        view = agent.call("get_task")
        fb = req["person_feedback"]
        words = fb["text"]
        if fb["reply_to_delivery"] and words.startswith("可以"):  # a reply that only accepts it
            agent.call("accept_for_person", quote=words[:6])
            return "accepted"
        if os.environ.get("FH_INTAKE") == "voidnew" and not fb["decided_to_rework_here"]:
            agent.call("void_check", check_id=view["acceptance_checks"][0]["id"], quote=words[:8])
        if "新需求" in words and not fb["decided_to_rework_here"]:
            agent.call("propose_new_requirement", reason="the words ask for a feature the requirement did not mention")
            return "proposed"
        files = view["task"]["files"]
        last = next((f for f in files if os.path.basename(f).startswith("app")), files[-1])
        mode = os.environ.get("FH_INTAKE", "file")
        if mode == "void":
            agent.call("void_check", check_id=view["acceptance_checks"][0]["id"], quote=words[:8])
        defect = {"check_id": "person", "file": last, "quote": words[:8],
                  "summary": f"{last}: what the person describes still happens"}
        if mode == "readme":
            defect.update(file="README.md", add_file=True)
        agent.call("file_feedback", defects=[defect])
        return "filed"
    if agent.purpose == "report":
        agent.call("get_task")
        agent.call("write_report", text="交付了，打开就能用。")
        return "reported"
    return scenarios.ruling(agent)


def implementer(agent) -> str:
    view = agent.call("get_task")
    task = view["task"]
    if agent.purpose == "resolve":
        mode = os.environ.get("FH_RESOLVE", "resolve")
        if mode == "giveup":  # it never asks the person (v0.12): it leaves the planner a note and submits nothing
            agent.call("leave_note", kind="person", text="两边的改动没法同时保留，要保留哪一边？")
            return "left a note"
        if mode == "resolve":
            for f in view["merge_conflict"]["files"]:
                kept = [line for line in agent.read(f).splitlines(keepends=True)
                        if not line.startswith(("<<<<<<< ", "=======", ">>>>>>> "))]
                agent.write(f, "".join(kept))
        agent.call("submit_change", summary="kept both sides")
        return "resolved"
    for d in view["defects"]:
        if d["status"] == "open":
            path = os.path.join(agent.cwd, d["file"])
            agent.write(d["file"], (agent.read(d["file"]) if os.path.exists(path) else "") + f"# fixed {d['id']}\n")
            agent.call("mark_fixed", defect_id=d["id"], note="fixed")
    if "parts" not in view:  # a part writes its own files; the integration only fixes
        for name in task["files"]:
            agent.write(name, f"# {task['id']} done\n")
    agent.call("submit_change", summary="done")
    return "submitted"


def reviewer(agent) -> str:
    if agent.purpose == "align":  # the plan check before work starts (design 5.10): nothing to raise
        agent.call("finish_alignment")
        return "nothing to raise"
    view = agent.call("get_task")
    for d in view["defects"]:
        if d["status"] == "fixed":
            agent.call("verify_fix", defect_id=d["id"], passed=f"# fixed {d['id']}" in agent.read(d["file"]),
                       note="checked")
    agent.call("finish_review", verdict="approve")
    return "approved"


# --- flows --------------------------------------------------------------------------------------

class Flow(FlowCase):
    def init(self, **harness):
        super().init(planner=M + "planner", implementer=M + "implementer", reviewer=M + "reviewer")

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
        self.assertEqual(self.store().requirement(rid)["status"], AWAITING, out)
        return out

    def integ(self, rid="R-1") -> dict:
        return self.store().integration(rid)


class Accept(Flow):
    SHARED = True

    def build(self):
        self.first = self.deliver()
        self.trees_waiting = self.worktrees()
        self.main_waiting = git(self.repo, "rev-parse", "main")
        self.req_branch = git(self.repo, "rev-parse", self.branch("R-1"))
        self.status_waiting = self.ok("status")
        self.accepted = self.ok("accept", "R-1", "--note", "可以，谢谢")
        self.code, self.out = self.run_fh()

    def test_the_report_waits_for_the_person_with_the_work_already_in_main(self):
        self.assertIn("WAITING FOR A PERSON — R-1 is delivered", self.first)
        self.assertIn("freehands accept R-1", self.first)
        self.assertEqual(self.main_waiting, self.req_branch)
        self.assertLessEqual({"core.py", "app.py"}, set(self.main_files()))

    def test_status_says_it_waits(self):
        self.assertIn("R-1 is delivered and waits for you", self.status_waiting)

    def test_while_it_waits_its_worktrees_are_gone_and_its_branches_kept(self):
        self.assertEqual([os.path.basename(t) for t in self.trees_waiting][1:], ["review"], self.trees_waiting)
        self.assertIn(self.branch("R-1"), self.branches())

    def test_accepting_ends_it_with_the_persons_words_kept(self):
        self.assertEqual(self.code, 0, self.out)
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], "delivered")
        self.assertEqual([n["text"] for n in s.notes("R-1") if n["kind"] == "accept"], ["可以，谢谢"])
        self.assertEqual(len(s.reports("R-1")), 1)




class SendBack(Flow):
    SHARED = True

    def build(self):
        self.deliver()
        s = self.store()
        self.integ_id = self.integ()["id"]
        self.before = {"main": git(self.repo, "rev-parse", "main"),
                       "planner_checks": s._one("SELECT COUNT(*) AS n FROM checks WHERE source = 'planner'")["n"]}
        self.ok("rework", "R-1", "--note", NOTE)
        self.after_send = s.requirement("R-1")["status"]
        self.second = self.run_to(3)
        self.ok("accept", "R-1")
        self.end = self.run_to(0)

    def test_sending_back_reopens_the_same_requirement(self):
        self.assertEqual(self.after_send, "approved")
        self.assertEqual([n["text"] for n in self.store().notes("R-1") if n["kind"] == "rework"], [NOTE])

    def test_the_words_become_one_check_of_the_persons_verbatim_and_the_planner_wrote_none(self):
        s = self.store()
        human = [c for c in s.checks(self.integ_id) if c["source"] == "human"]
        self.assertEqual([c["text"] for c in human], [NOTE])
        self.assertEqual(s._one("SELECT COUNT(*) AS n FROM checks WHERE source = 'planner'")["n"],
                         self.before["planner_checks"])

    def test_the_planner_filed_defects_that_quote_the_words_and_come_from_the_person(self):
        defects = self.store().defects(self.integ_id)
        self.assertEqual(len(defects), 1)
        self.assertTrue(defects[0]["from_person"])
        self.assertEqual(defects[0]["status"], "closed")

    def test_the_rework_reached_main_and_a_second_report_waits_again(self):
        s = self.store()
        self.assertNotEqual(git(self.repo, "rev-parse", "main"), self.before["main"])
        self.assertIn("# fixed", self.main_file("app.py"))
        self.assertEqual(len(s.reports("R-1")), 2)
        self.assertIn("WAITING FOR A PERSON — R-1 is delivered", self.second)
        self.assertEqual(s.requirement("R-1")["status"], "delivered")

    def test_sessions_after_the_send_back(self):
        purposes = self.purposes()
        tail = purposes[purposes.index("intake"):]
        self.assertEqual(tail, ["intake", "implement", "review", "report"], purposes)

    def test_the_feedback_is_filed_and_the_planner_sees_earlier_reports(self):
        s = self.store()
        self.assertEqual([f["status"] for f in s.feedback("R-1")], ["filed"])
        view = s.act(*SYS, "get_requirement", requirement_id="R-1")
        self.assertEqual(len(view["earlier_reports"]), 1)
        self.assertNotIn("person_feedback", view)

    def test_no_refused_actions(self):
        refused = [e for e in self.events("file_feedback", ok=False) + self.events("write_report", ok=False)]
        self.assertEqual(refused, [])


ACCEPTING = "可以，没问题，就这样合并吧"


class ReplyAccepts(Flow):
    SHARED = True

    def build(self):
        self.deliver()
        self.main_before = git(self.repo, "rev-parse", "main")
        self.ok("reply", "R-1", "--note", ACCEPTING)
        self.after_reply = self.store().requirement("R-1")["status"]
        self.code, self.out = self.run_fh()

    def test_the_words_are_kept_and_the_planner_reads_them(self):
        s = self.store()
        self.assertEqual(self.after_reply, "approved")
        self.assertEqual([n["text"] for n in s.notes("R-1") if n["kind"] == "reply"], [ACCEPTING])
        self.assertEqual(self.purposes()[-1], "intake")

    def test_the_planner_ends_it_as_accepted_and_nothing_is_reworked(self):
        s = self.store()
        self.assertEqual(self.code, 0, self.out)
        self.assertEqual(s.requirement("R-1")["status"], "delivered")
        self.assertEqual([f["status"] for f in s.feedback("R-1")], ["accepted"])
        self.assertEqual(s.defects(self.integ()["id"]), [])
        self.assertEqual(git(self.repo, "rev-parse", "main"), self.main_before)
        self.assertEqual(len(s.reports("R-1")), 1)

    def test_the_person_sees_their_words_and_that_it_ended(self):
        from freehands import timeline
        items = timeline.conversation(self.store(), "R-1")
        self.assertEqual([(i["kind"], i["who"]) for i in items[-2:]], [("reply", "human"), ("notice", "freehands")])
        self.assertEqual(items[-2]["text"], ACCEPTING)


class ReplyAsksForChanges(Flow):  # not shared: the second test sends the delivery back again

    def build(self):
        self.deliver()
        self.ok("reply", "R-1", "--note", NOTE)
        self.second = self.run_to(3)

    def test_it_is_taken_in_like_a_send_back_and_delivered_again(self):
        s = self.store()
        self.assertEqual([f["status"] for f in s.feedback("R-1")], ["filed"])
        defects = s.defects(self.integ()["id"])
        self.assertEqual(len(defects), 1)
        self.assertTrue(defects[0]["from_person"])
        self.assertEqual(len(s.reports("R-1")), 2)
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.second)

    def test_accepting_for_the_person_is_refused_on_a_send_back(self):
        self.ok("rework", "R-1", "--note", "可以是可以，但是跨午夜还是不对")
        s = self.store()
        with self.assertRaisesRegex(RuleError, "did not accept it"):
            s.act("agy", "planner", "accept_for_person", task_id=self.integ()["id"], quote="可以是可以")


class NewRequirement(Flow):
    def build(self):
        self.deliver()
        self.ok("rework", "R-1", "--note", NEW)
        self.asked = self.run_to(3)

    def question(self) -> dict:
        return self.store().open_decision("R-1")

    def test_the_planner_only_proposes_and_the_person_is_asked(self):
        d = self.question()
        self.assertIsNotNone(d, self.asked)
        self.assertIsNone(d["task_id"])
        self.assertEqual(d["options"][:2], ["就在这条里改", "作为一条新需求，另外做"])
        self.assertEqual(len(self.store().requirements()), 1)

    def test_a_new_requirement_verbatim_with_the_old_ones_context(self):
        self.ok("answer", self.question()["id"], "1")
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING)
        self.assertEqual(s.requirement("R-2")["text"], NEW)
        self.assertEqual(s.requirement("R-2")["status"], "draft")
        view = s.act(*SYS, "get_requirement", requirement_id="R-2")
        self.assertEqual(view["follows"]["id"], "R-1")
        self.assertEqual(view["follows"]["report"], s.requirement("R-1")["report"])
        self.run_to(3)  # R-2 is planned and waits for approval; R-1 still waits for acceptance
        self.assertEqual(s.requirement("R-2")["status"], "awaiting_approval")

    def test_a_check_voided_before_the_split_comes_back(self):
        self.ok("answer", self.question()["id"], "1")  # the first send-back: a new requirement
        os.environ["FH_INTAKE"] = "voidnew"
        self.ok("rework", "R-1", "--note", NEW + "，顺便")  # a second one: the planner voids a check, then proposes
        self.run_to(3)
        s = self.store()
        self.assertEqual(len(s._all("SELECT id FROM checks WHERE status = 'void'")), 1)
        self.ok("answer", self.question()["id"], "1")
        self.assertEqual(s._all("SELECT id FROM checks WHERE status = 'void'"), [])
        self.assertEqual(s.requirement("R-1")["status"], AWAITING)

    def test_rework_here_files_defects_after_all(self):
        self.ok("answer", self.question()["id"], "0")
        self.run_to(3)
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING)
        self.assertEqual([f["status"] for f in s.feedback("R-1")], ["filed"])
        self.assertEqual(len(s.reports("R-1")), 2)


class GiveUp(Flow):
    def test_stopping_a_requirement_delivered_before_accepts_the_last_delivery(self):
        self.deliver()
        main = git(self.repo, "rev-parse", "main")
        self.ok("rework", "R-1", "--note", NEW)
        self.run_to(3)
        d = self.store().open_decision("R-1")
        self.ok("answer", d["id"], str(len(d["options"]) - 1))  # the system's own option: stop
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], "delivered")
        self.assertEqual(self.integ()["status"], "merged")
        self.assertEqual([f["status"] for f in s.feedback("R-1")], ["withdrawn"])
        self.assertEqual(git(self.repo, "rev-parse", "main"), main)
        self.assertEqual(self.run_fh()[0], 0)


class Outside(Flow):
    def test_a_file_outside_the_plan_is_added_to_the_work(self):
        self.deliver()
        os.environ["FH_INTAKE"] = "readme"
        self.ok("rework", "R-1", "--note", "说明文件里没写怎么打开，补上")
        self.run_to(3)
        s = self.store()
        self.assertIn("README.md", s._task_files(s._task(self.integ()["id"])))
        self.assertIn("# fixed", self.main_file("README.md"))
        added = [json.loads(e["detail"])["result"] for e in self.events("file_feedback", ok=True)]
        self.assertEqual(added[0]["files_added"], ["README.md"])

    def test_a_contradicted_check_is_voided_by_a_quote(self):
        self.deliver()
        os.environ["FH_INTAKE"] = "void"
        self.ok("rework", "R-1", "--note", "长休息应该是二十分钟，不是十五分钟")
        self.run_to(3)
        voided = self.store()._all("SELECT * FROM checks WHERE status = 'void'")
        self.assertEqual(len(voided), 1)
        self.assertEqual(voided[0]["void_quote"], "长休息应该是二十")


class PersonDefects(Flow):
    SHARED = True

    def build(self):
        self.deliver()
        self.ok("rework", "R-1", "--note", NOTE)
        self.run_to(3)

    def reopened(self):
        s = self.store()
        tid = self.integ()["id"]
        did = s.defects(tid)[0]["id"]
        s.db.execute("UPDATE defects SET status = 'open' WHERE id = ?", (did,))
        s.db.execute("UPDATE memos SET status = 'ruled', settled = 1 WHERE task_id = ?", (tid,))
        s.db.execute("UPDATE tasks SET status = 'rework', resume_status = NULL WHERE id = ?", (tid,))
        return s, tid, did

    def test_the_implementer_may_say_it_cannot_be_done_but_no_agent_lets_it_go(self):
        # v0.12 (design 5.12): before, the implementer could not dispute such a defect at all and had to ask the
        # person itself. Now it leaves the planner a note; the planner may uphold the defect, and cannot close
        # it by quoting what the person said in the send-back, or before it: only what they say later.
        s, tid, did = self.reopened()
        note = s.act("dsh", "implementer", "leave_note", task_id=tid, kind="ruling", text="cannot be done",
                     defect_id=did)["note_id"]
        s.act("scheduler", "system", "hold_for_notes", task_id=tid)
        for quote in (NOTE[:8], s.requirement("R-1")["text"][:8]):
            with self.assertRaisesRegex(RuleError, "comes from the person's own words"):
                s.act("agy", "planner", "rule_note", task_id=tid, note_id=note, verdict="let_through", reason="beyond",
                      quote=quote)
        s.act("agy", "planner", "rule_note", task_id=tid, note_id=note, verdict="refuse", reason="they asked for it")
        self.assertEqual(s.defects(tid)[0]["status"], "open")

    def test_a_ruling_cannot_dismiss_them(self):
        s, tid, did = self.reopened()
        s.db.execute("UPDATE tasks SET status = 'noted', resume_status = 'rework' WHERE id = ?", (tid,))
        with self.assertRaisesRegex(RuleError, "comes from the person's own words"):
            s.act("agy", "planner", "dismiss_defect", task_id=tid, defect_id=did, reason="beyond", quote=NOTE[:8])
        self.assertEqual(s.defects(tid)[0]["status"], "open")


class Rules(Flow):
    def test_only_the_person_accepts_or_sends_back_and_only_while_it_waits(self):
        self.deliver()
        s = self.store()
        for role in ("planner", "implementer", "reviewer"):
            with self.assertRaises(RuleError):
                s.act("x", role, "send_back", requirement_id="R-1", text="不对")
        with self.assertRaisesRegex(RuleError, "say what is wrong"):
            s.act("human", "human", "send_back", requirement_id="R-1", text="  ")
        self.ok("accept", "R-1")
        with self.assertRaisesRegex(RuleError, "only a delivery waiting"):
            s.act("human", "human", "send_back", requirement_id="R-1", text="不对")
        with self.assertRaisesRegex(RuleError, "only a delivery waiting"):
            s.act("human", "human", "accept_delivery", requirement_id="R-1")
        with self.assertRaisesRegex(RuleError, "only a delivery waiting"):
            s.act("human", "human", "reply_delivery", requirement_id="R-1", text="可以")
        for role in ("planner", "implementer", "reviewer"):
            with self.assertRaises(RuleError):
                s.act("x", role, "reply_delivery", requirement_id="R-1", text="可以")

    def test_intake_rules(self):
        self.deliver()
        self.ok("rework", "R-1", "--note", NOTE)
        s = self.store()
        tid = self.integ()["id"]

        def file(**d):
            return s.act("agy", "planner", "file_feedback", task_id=tid, defects=[
                {"check_id": "person", "file": "app.py", "summary": "wrong", "quote": NOTE[:8], **d}])
        with self.assertRaisesRegex(RuleError, "copied exactly"):
            file(quote="意思差不多的话")
        with self.assertRaisesRegex(RuleError, "name the file"):
            file(file=" ")
        with self.assertRaisesRegex(RuleError, "C-99 is not an acceptance check"):
            file(check_id="C-99")
        with self.assertRaisesRegex(RuleError, "task that reviews the whole"):
            s.act("agy", "planner", "file_feedback", task_id=scenarios_task(s), defects=[])
        # v0.12, stage 0: a file the plan did not name is taken as it is, with no `add_file` (it was refused with
        # "not a file of this requirement" before), and nothing is added to the plan's files for it
        made = file(file="other.py")
        self.assertEqual(made["files_added"], [])
        self.assertEqual([d["file"] for d in s.defects(tid)], ["other.py"])
        self.assertNotIn("other.py", s.act("scheduler", "system", "get_task", task_id=tid)["task"]["files"])
        with self.assertRaisesRegex(RuleError, "no words from the person"):
            file()

    def test_auto_accept_is_opt_in(self):
        self.ok("config", "acceptance.auto_accept_s", "0")
        self.ok("submit", "做一个小东西")
        self.run_to(3)
        self.ok("approve", "R-1")
        self.run_to(0)
        accepted = self.events("accept_delivery", ok=True)
        self.assertEqual([e["role"] for e in accepted], ["system"])


class SingleTask(FlowCase):
    """v0.1's scripted agents: create_task, one task, no plan (C10)."""

    def test_a_single_task_ends_at_delivery_and_cannot_be_sent_back(self):
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], "delivered")
        with self.assertRaisesRegex(RuleError, "only a delivery waiting"):
            s.act("human", "human", "send_back", requirement_id="R-1", text="不对")


def scenarios_task(store) -> str:
    """A task with no send-back waiting: a dev part of R-1."""
    return next(t["id"] for t in store._active_tasks("R-1") if t["kind"] == "dev")


class Conflict(Flow):
    """R-1 and R-2 own the same file and run at once: whichever reaches main second conflicts."""

    def two_at_once(self, *modes) -> str:
        self.ok("submit", "第一件事 [files: shared.py, a.py]")
        self.ok("submit", "第二件事 [files: shared.py, b.py]")
        self.run_to(3)
        self.ok("approve", "R-1")
        self.ok("approve", "R-2")
        return self.run_fh()[1]

    def conflicted(self) -> str:
        rows = [json.loads(e["detail"]) for e in self.events("record_conflict", ok=True)]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]["requirement"]

    def test_resolved_reviewed_again_and_main_only_fast_forwards(self):
        out = self.two_at_once()
        s = self.store()
        self.assertEqual({s.requirement(r)["status"] for r in ("R-1", "R-2")}, {AWAITING}, out)
        second = self.conflicted()
        self.assertIn("resolve", self.purposes(second))
        purposes = self.purposes(second)
        self.assertEqual(purposes[purposes.index("resolve") + 1], "review", purposes)
        shared = self.main_file("shared.py")
        self.assertEqual(sorted(l for l in shared.splitlines() if l.startswith("# T-")), sorted(
            f"# {t['id']} done" for r in ("R-1", "R-2") for t in s._active_tasks(r)
            if t["kind"] == "dev" and "shared.py" in json.loads(t["files"])))
        self.assertNotIn("<<<<<<<", shared)
        # The resolution is a merge commit with both parents, made in FreeHands' worktree, not the person's checkout.
        merges = git(self.repo, "log", "--merges", "--format=%s", "main").splitlines()
        self.assertTrue(any("conflicts resolved" in m for m in merges), merges)
        # main only fast-forwarded: its tip is the second requirement's branch, and the person's checkout made
        # no merge commit of its own
        self.assertEqual(git(self.repo, "rev-parse", "main"), git(self.repo, "rev-parse", self.branch(second)))
        self.assertFalse(any(m.startswith("Merge branch") for m in merges), merges)
        self.ok("accept", "R-1")
        self.ok("accept", "R-2")
        self.run_to(0)

    def test_markers_left_go_to_the_planner_and_after_its_ruling_a_new_resolver_starts(self):
        # v0.12 (design 5.12, 7.3): the system's note, not its question. Here the planner puts it to the person
        # (FH_RULING_MODE), and rules once they have answered; tests/test_v012_notes.py has it rule by itself.
        os.environ.update(FH_RESOLVE="markers", FH_RULING_MODE="escalate")
        self.two_at_once()
        second = self.conflicted()
        s = self.store()
        (note,) = s.memos(second)
        self.assertEqual((note["author"], note["topic"]), ("system", "conflict"))
        self.assertIn("still hold conflict markers", note["text"])
        d = s.open_decision(second)
        self.assertIsNotNone(d)
        self.assertEqual((d["role"], d["task_id"]), ("planner", s.integration(second)["id"]))
        self.assertEqual(s.integration(second)["status"], "noted")
        os.environ["FH_RESOLVE"] = "resolve"
        self.ok("answer", d["id"], "0")
        self.run_to(3)
        self.assertEqual(self.purposes(second).count("resolve"), 2, self.purposes(second))
        self.assertEqual(self.store().requirement(second)["status"], AWAITING)
        self.assertNotIn("<<<<<<<", self.main_file("shared.py"))

    def test_a_resolver_that_gives_up_leaves_the_planner_a_note_and_only_the_planner_asks(self):
        os.environ.update(FH_RESOLVE="giveup", FH_RULING_MODE="escalate")
        self.two_at_once()
        second = self.conflicted()
        s = self.store()
        (note,) = s.memos(second)
        self.assertEqual((note["author"], note["kind"]), ("implementer", "person"))
        self.assertIn("没法同时保留", note["text"])
        d = s.open_decision(second)
        self.assertIsNotNone(d)
        self.assertEqual(d["role"], "planner")
        self.assertEqual([e["role"] for e in self.events("escalate")], ["planner"])

    def test_gate_on_makes_the_second_wait_and_nothing_conflicts(self):
        self.ok("config", "gate", "on")
        out = self.two_at_once()
        self.assertIn("waits for R-1", out)
        self.assertEqual(self.events("record_conflict"), [])


class Git(unittest.TestCase):
    """gitops on its own: a repository where main and a branch both changed one file."""

    def setUp(self):
        import shutil
        import tempfile
        from freehands import gitops
        self.g = gitops
        self.repo = tempfile.mkdtemp(prefix="fh-git-")
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        gitops.init_repo(self.repo)
        self.write("shared.py", "base\n")
        self.write("other.py", "base\n")
        self.commit("base")
        gitops.git(self.repo, "branch", "req")
        self.write("shared.py", "main\n")
        self.write("other.py", "main\n")
        self.write("added.py", "from main\n")
        self.commit("main moves")
        self.tree = os.path.join(self.repo, "..", os.path.basename(self.repo) + "-req")
        self.addCleanup(shutil.rmtree, self.tree, ignore_errors=True)
        gitops.git(self.repo, "worktree", "add", "-q", self.tree, "req")
        with open(os.path.join(self.tree, "shared.py"), "w") as f:
            f.write("req\n")
        gitops.git(self.tree, "add", "-A")
        gitops.git(self.tree, *gitops.NO_HOOKS, "commit", "-q", "-m", "req side")

    def write(self, name, text, where=None):
        with open(os.path.join(where or self.repo, name), "w") as f:
            f.write(text)

    def commit(self, msg):
        self.g.git(self.repo, "add", "-A")
        self.g.git(self.repo, *self.g.NO_HOOKS, "commit", "-q", "-m", msg)

    def test_leftover_files_in_the_worktree_do_not_stop_main_coming_in(self):
        self.write("added.py", "left by an implementer outside its files\n", self.tree)  # untracked, main adds it
        tip, conflicted = self.g.merge_main_into(self.tree, "main", "Merge main")
        self.assertEqual(conflicted, ["shared.py"])
        self.assertTrue(self.g.merging(self.tree))

    def test_a_staged_edit_outside_the_allowed_files_does_not_reach_the_merge(self):
        _, conflicted = self.g.merge_main_into(self.tree, "main", "Merge main")
        self.write("shared.py", "req\nmain\n", self.tree)
        self.write("other.py", "sneaked in\n", self.tree)
        self.g.git(self.tree, "add", "other.py")  # an agent running git despite being told not to
        sha, _ = self.g.commit_merge(self.tree, lambda p: p in conflicted, "resolved", "S-1")
        self.assertEqual(self.g.git(self.tree, "show", f"{sha}:other.py"), "main")
        self.assertEqual(self.g.git(self.tree, "show", f"{sha}:shared.py"), "req\nmain")
        self.assertEqual(len(self.g.git(self.tree, "log", "-1", "--format=%P", sha).split()), 2)
        self.assertEqual(self.g.commit_merge(self.tree, lambda p: True, "again", "S-1")[0], sha)  # idempotent

    def test_an_undone_merge_is_noticed(self):
        self.g.merge_main_into(self.tree, "main", "Merge main")
        self.assertTrue(self.g.resolution_pending(self.tree, "S-1"))
        self.g.git(self.tree, "merge", "--abort")
        self.assertFalse(self.g.resolution_pending(self.tree, "S-1"))


class Accounts(Flow):
    def test_an_account_question_never_lands_on_a_requirement_waiting_for_acceptance(self):
        self.deliver()
        self.ok("submit", "第二件事 [files: z.py]")
        s = self.store()
        self.assertEqual(s._affected(None), "R-2")
        self.assertEqual(s._affected("R-1"), "R-2")


if __name__ == "__main__":
    unittest.main()
