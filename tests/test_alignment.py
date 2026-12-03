"""Direction 2 (design 5.10, milestone M9): the plan is checked before its first part starts, with the fake harness
and no model.

    NothingRaised   the aligner raises nothing: no planner session, work starts
    Adopted         the aligner raises a conflict quoting the spec; the planner revises the spec by exact replacement
                    and adopts it; the implementer works from the revised spec; every revision is kept; checks stay
    Kept            the planner keeps the spec: nothing changes, the point is answered
    Failed          an aligner or planner session that does not finish: the check fails and work starts anyway
    Rules           no part starts while the plan is checked; quotes; what revise_spec asks for; who may do what
    Off             `config align off`; v0.1's single task is never checked

Run:  python3 -m unittest tests.test_alignment -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands.store import RuleError  # noqa: E402
from tests.test_flow import FlowCase  # noqa: E402

M = "fake:tests.test_alignment:"
SYS = ("scheduler", "system")
WRONG = "日期变了先把今日计数清零，再扣减经过的时间。"
RIGHT = "一个番茄在哪一天结束，就记在哪一天。"
SPEC = "Write timer.py. " + WRONG + " Keep the cycle across reloads."


# --- scripted agents ----------------------------------------------------------------------------

def planner(agent) -> str:
    if agent.purpose == "plan":
        agent.call("get_requirement")
        agent.call("create_plan", summary="写一个计时器，整体检查一遍再交给你。", tasks=[
            {"name": "timer", "title": "计时", "spec": SPEC, "files": ["timer.py"],
             "checks": ["跨午夜结束的番茄记在它结束的那一天。", "timer.py exists."], "depends_on": [],
             "review_first": False}])
        return "1"
    if agent.purpose == "settle":
        req = agent.call("get_requirement")
        mode = os.environ.get("FH_SETTLE", "adopt")
        if mode == "crash":
            raise RuntimeError("the planner fell over")
        for p in req["alignment"]["points"]:
            if p["status"] != "open":
                continue
            if mode == "adopt":
                agent.call("revise_spec", part=p["part"], old=WRONG, new=RIGHT, flags=[p["id"]])
                agent.call("answer_flag", flag_id=p["id"], adopt=True, note="改成只写结果")
            else:
                agent.call("answer_flag", flag_id=p["id"], adopt=False, note="说明这样写没有问题")
        return "settled"
    agent.call("get_task")
    agent.call("write_report", text="交付了。")
    return "reported"


def implementer(agent) -> str:
    view = agent.call("get_task")
    evidence = os.environ.get("FH_EVIDENCE")
    if evidence:
        with open(evidence, "a") as f:
            f.write(json.dumps({"spec": view["task"]["spec"]}, ensure_ascii=False) + "\n")
    for d in view["defects"]:
        if d["status"] == "open":
            agent.call("mark_fixed", defect_id=d["id"], note="fixed")
    for name in view["task"]["files"]:
        agent.write(name, "# done\n")
    agent.call("submit_change", summary="done")
    return "submitted"


def reviewer(agent) -> str:
    if agent.purpose == "align":
        req = agent.call("get_requirement")
        mode = os.environ.get("FH_ALIGN", "none")
        if mode == "crash":
            raise RuntimeError("the aligner fell over")
        if mode == "limit":  # the account's usage limit, as Codex says it (tests/test_m45.py)
            sys.stderr.write("You've hit your usage limit. Upgrade to Pro, or try again in 20m.\n")
            sys.stderr.flush()
            raise SystemExit(1)
        if mode == "conflict":
            part = req["plans"][0]
            agent.call("flag_issue", part=part["task_id"], kind="conflict",
                       text="照这句写，午夜前结束、午夜后才被看到的番茄会记到第二天", quote=WRONG,
                       check_id=part["checks"][0]["id"])
        agent.call("finish_alignment")
        return "checked"
    view = agent.call("get_task")
    agent.call("finish_review", verdict="approve")
    return str(len(view["defects"]))


# --- flows --------------------------------------------------------------------------------------

class Flow(FlowCase):
    def init(self, **harness):
        super().init(planner=M + "planner", implementer=M + "implementer", reviewer=M + "reviewer")

    def ok(self, *argv) -> str:
        code, out = self.cli(*argv)
        self.assertEqual(code, 0, out)
        return out

    def approved(self) -> None:
        self.ok("submit", "做一个计时器")
        self.assertEqual(self.run_fh()[0], 3)
        self.ok("approve", "R-1")

    def part(self) -> dict:
        return next(t for t in self.store()._active_tasks("R-1") if t["kind"] == "dev")

    def seen_specs(self) -> list[str]:
        with open(os.environ["FH_EVIDENCE"]) as f:
            return [json.loads(line)["spec"] for line in f]


class NothingRaised(Flow):
    def test_no_planner_session_and_work_starts(self):
        self.approved()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)  # delivered, waiting for acceptance
        purposes = self.purposes()
        self.assertEqual(purposes[:4], ["converse", "plan", "align", "implement"], purposes)
        self.assertNotIn("settle", purposes)
        self.assertEqual(self.store().alignment("R-1")["status"], "done")


class Adopted(Flow):
    SHARED = True

    def build(self):
        os.environ["FH_ALIGN"] = "conflict"
        os.environ["FH_EVIDENCE"] = os.path.join(self.tmp, "evidence.jsonl")
        self.approved()
        self.checks_before = [c["text"] for c in self.store().checks(self.part()["id"])]
        self.code, self.out = self.run_fh()

    def test_the_planner_revised_the_spec_and_the_implementer_worked_from_it(self):
        self.assertEqual(self.code, 3, self.out)
        self.assertEqual(self.purposes()[:5], ["converse", "plan", "align", "settle", "implement"], self.purposes())
        spec = self.part()["spec"]
        self.assertIn(RIGHT, spec)
        self.assertNotIn(WRONG, spec)
        self.assertEqual(self.seen_specs()[0], spec)

    def test_every_revision_is_kept_with_its_point(self):
        s = self.store()
        revs = s.spec_revisions(self.part()["id"])
        self.assertEqual([(r["old"], r["new"], json.loads(r["flags"])) for r in revs], [(WRONG, RIGHT, ["F-1"])])
        flags = s.align_flags("R-1")
        self.assertEqual([(f["kind"], f["status"], f["quote"]) for f in flags], [("conflict", "adopted", WRONG)])
        self.assertEqual(s.alignment("R-1")["status"], "done")

    def test_checks_are_untouched(self):
        self.assertEqual([c["text"] for c in self.store().checks(self.part()["id"])], self.checks_before)

    def test_no_refused_actions(self):
        refused = [e for e in self.store().events() if not e["ok"]]
        self.assertEqual(refused, [])


class Kept(Flow):
    def test_the_planner_keeps_the_spec(self):
        os.environ["FH_ALIGN"] = "conflict"
        os.environ["FH_SETTLE"] = "keep"
        self.approved()
        self.assertEqual(self.run_fh()[0], 3)
        s = self.store()
        self.assertIn(WRONG, self.part()["spec"])
        self.assertEqual([f["status"] for f in s.align_flags("R-1")], ["kept"])
        self.assertEqual(s.spec_revisions(self.part()["id"]), [])
        self.assertEqual(s.alignment("R-1")["status"], "done")


class Failed(Flow):
    def test_an_aligner_that_does_not_finish_fails_the_check_and_work_starts(self):
        os.environ["FH_ALIGN"] = "crash"
        self.approved()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        s = self.store()
        self.assertEqual(s.alignment("R-1")["status"], "failed")
        self.assertEqual(s.requirement("R-1")["status"], "awaiting_acceptance")
        self.assertIn("work starts on the specs as they are", out)
        self.assertEqual(self.purposes().count("align"), 1)

    def test_a_planner_that_does_not_finish_leaves_the_points_unanswered(self):
        os.environ["FH_ALIGN"] = "conflict"
        os.environ["FH_SETTLE"] = "crash"
        self.approved()
        self.assertEqual(self.run_fh()[0], 3)
        s = self.store()
        self.assertEqual(s.alignment("R-1")["status"], "failed")
        self.assertEqual([f["status"] for f in s.align_flags("R-1")], ["unanswered"])
        self.assertIn(WRONG, self.part()["spec"])


class Rules(Flow):
    def setup_check(self):
        self.approved()
        s = self.store()
        s.act(*SYS, "begin_alignment", requirement_id="R-1")
        return s, self.part()["id"]

    def test_no_part_starts_while_the_plan_is_checked(self):
        s, tid = self.setup_check()
        with self.assertRaisesRegex(RuleError, "being checked"):
            s.act(*SYS, "start_work", task_id=tid)

    def test_flag_rules(self):
        s, tid = self.setup_check()

        def flag(**kw):
            args = {"part": tid, "kind": "conflict", "text": "不对", "quote": WRONG, **kw}
            return s.act("codex", "reviewer", "flag_issue", requirement_id="R-1", **args)
        with self.assertRaisesRegex(RuleError, "copied exactly"):
            flag(quote="意思差不多的一句话")
        with self.assertRaisesRegex(RuleError, "quotes the words"):
            flag(quote="")
        with self.assertRaisesRegex(RuleError, "not a part"):
            flag(part="T-99")
        with self.assertRaisesRegex(RuleError, "not an acceptance check"):
            flag(check_id="C-99")
        flag(kind="ambiguity", quote="")  # an ambiguity need not quote
        with self.assertRaisesRegex(RuleError, "raised already"):
            flag(kind="ambiguity", quote="")
        with self.assertRaises(RuleError):
            s.act("dsh", "implementer", "flag_issue", requirement_id="R-1", part=tid, kind="ambiguity", text="x")

    def test_revise_spec_replaces_exact_text_and_says_which_points_it_answers(self):
        s, tid = self.setup_check()
        s.act("codex", "reviewer", "flag_issue", requirement_id="R-1", part=tid, kind="conflict", text="不对",
              quote=WRONG)
        with self.assertRaisesRegex(RuleError, "being checked now"):  # still aligning: no revision yet
            s.act("agy", "planner", "revise_spec", requirement_id="R-1", part=tid, old=WRONG, new=RIGHT, flags=["F-1"])
        s.act("codex", "reviewer", "finish_alignment", requirement_id="R-1")

        def revise(old, new="x", **more):
            return s.act("agy", "planner", "revise_spec", requirement_id="R-1", part=tid, old=old, new=new, **more)
        with self.assertRaisesRegex(RuleError, "appears 0 times"):
            revise("不在说明里的话", flags=["F-1"])
        with self.assertRaisesRegex(RuleError, "exactly once"):
            revise("e", flags=["F-1"])  # appears more than once
        with self.assertRaisesRegex(RuleError, "say why"):
            revise(WRONG, RIGHT)
        with self.assertRaisesRegex(RuleError, "F-9 is not a point raised"):
            revise(WRONG, RIGHT, flags=["F-9"])
        with self.assertRaisesRegex(RuleError, "first revise the spec"):
            s.act("agy", "planner", "answer_flag", requirement_id="R-1", flag_id="F-1", adopt=True, note="采纳")
        revise(WRONG, RIGHT, flags=["F-1"])
        self.assertIn(RIGHT, self.part()["spec"])
        s.act("agy", "planner", "answer_flag", requirement_id="R-1", flag_id="F-1", adopt=True, note="采纳")
        self.assertEqual(s.plan_changes("R-1"), [], "the plan check's revisions are its own record (design 5.10)")

    def test_d14_a_revision_has_no_size_limit_and_every_one_is_kept(self):
        # Until v0.12 a revision replaced at most 600 characters and a third of the spec, and half of it in all:
        # a planner that saw the spec was wrong could not put it right (D14). The limit is gone; the record stays.
        s, tid = self.setup_check()
        sentences = [f"第{i:02d}句话写的是一个很普通的规定，这里只是用来凑长度。" for i in range(60)]
        whole = "".join(sentences)
        s.db.execute("UPDATE tasks SET spec = ? WHERE id = ?", (whole, tid))
        s.act("codex", "reviewer", "flag_issue", requirement_id="R-1", part=tid, kind="ambiguity", text="整份都要改")
        s.act("codex", "reviewer", "finish_alignment", requirement_id="R-1")
        s.act("agy", "planner", "revise_spec", requirement_id="R-1", part=tid, old=whole, new="x" * 5000, flags=["F-1"])
        self.assertEqual(self.part()["spec"], "x" * 5000)
        s.act("agy", "planner", "revise_spec", requirement_id="R-1", part=tid, old="x" * 5000, new="写清楚每个接口。",
              reason="shorter is clearer")
        kept = s.spec_revisions(tid)
        self.assertEqual([(r["n"], r["old"]) for r in kept], [(1, whole), (2, "x" * 5000)])
        self.assertEqual(kept[1]["reason"], "shorter is clearer")
        with self.assertRaises(RuleError):  # checks have no action at all in this step
            s.act("agy", "planner", "void_check", task_id=tid, check_id="C-1", quote="x" * 8)

    def test_answering_every_point_ends_the_check(self):
        s, tid = self.setup_check()
        s.act("codex", "reviewer", "flag_issue", requirement_id="R-1", part=tid, kind="ambiguity", text="两种读法")
        s.act("codex", "reviewer", "finish_alignment", requirement_id="R-1")
        self.assertEqual(s.alignment("R-1")["status"], "settling")
        with self.assertRaisesRegex(RuleError, "say in one sentence"):
            s.act("agy", "planner", "answer_flag", requirement_id="R-1", flag_id="F-1", adopt=False, note=" ")
        s.act("agy", "planner", "answer_flag", requirement_id="R-1", flag_id="F-1", adopt=False, note="不改")
        self.assertEqual(s.alignment("R-1")["status"], "done")
        with self.assertRaisesRegex(RuleError, "already"):
            s.act(*SYS, "begin_alignment", requirement_id="R-1")
        s.act(*SYS, "start_work", task_id=tid)


class Pauses(Flow):
    def test_a_usage_limit_in_the_aligners_session_waits_and_does_not_fail_the_check(self):
        os.environ["FH_ALIGN"] = "limit"
        self.approved()
        code, out = self.run_fh()
        self.assertEqual(code, 5, out)  # only an account's limit is left to wait for
        s = self.store()
        self.assertEqual(s.alignment("R-1")["status"], "aligning")
        self.assertEqual(self.part()["status"], "todo")

    def test_two_interrupted_sessions_fail_the_check_without_asking_the_person(self):
        self.approved()
        s = self.store()
        s.act(*SYS, "begin_alignment", requirement_id="R-1")
        for _ in range(2):
            token = s.act(*SYS, "begin_session", requirement_id="R-1", agent="codex", role="reviewer",
                          purpose="align")["token"]
            s.act(*SYS, "end_session", requirement_id="R-1", token=token, ok=False, error="interrupted")
        self.assertIsNone(s.open_decision("R-1"))  # no "might be stuck" question in this step
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(s.alignment("R-1")["status"], "failed")
        self.assertEqual(self.purposes().count("align"), 2)  # no third aligner

    def test_one_interrupted_session_is_retried(self):
        self.approved()
        s = self.store()
        s.act(*SYS, "begin_alignment", requirement_id="R-1")
        token = s.act(*SYS, "begin_session", requirement_id="R-1", agent="codex", role="reviewer",
                      purpose="align")["token"]
        s.act(*SYS, "end_session", requirement_id="R-1", token=token, ok=False, error="interrupted")
        self.assertEqual(self.run_fh()[0], 3)
        self.assertEqual(s.alignment("R-1")["status"], "done")
        self.assertEqual(self.purposes().count("align"), 2)


class Off(Flow):
    def test_turning_it_off_while_under_way_ends_the_check_and_work_starts(self):
        self.approved()
        s = self.store()
        s.act(*SYS, "begin_alignment", requirement_id="R-1")
        self.ok("config", "align", "OFF")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(s.alignment("R-1")["status"], "failed")
        self.assertIn("turned off", out)

    def test_config_align_off_skips_the_check(self):
        self.ok("config", "align", "off")
        self.approved()
        self.assertEqual(self.run_fh()[0], 3)
        self.assertNotIn("align", self.purposes())
        self.assertIsNone(self.store().alignment("R-1"))


class SingleTask(FlowCase):
    def test_v01s_single_task_is_never_checked(self):
        self.submit_and_approve()
        self.assertEqual(self.run_fh()[0], 0)
        self.assertNotIn("align", self.purposes())


if __name__ == "__main__":
    unittest.main()
