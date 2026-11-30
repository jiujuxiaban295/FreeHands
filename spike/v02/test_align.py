"""Rule tests for the alignment prototype (align.py), with no model. The plan is the real one of the
2026-11-30 pomodoro run (results/align-pomodoro-plan.json), and the conflict is the one it later cost
three rework rounds: tickTimer's spec says to zero the day's counters first, then deduct and settle.

Run:  python3 -m unittest spike/v02/test_align.py -v
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import align  # noqa: E402
from align import AlignStore, RuleError  # noqa: E402

PLAN = json.load(open(os.path.join(HERE, "results", "align-pomodoro-plan.json"), encoding="utf-8"))
QUOTE = "若 `todayKey && state.dailyDate !== todayKey`，先归零 `completedToday`、`completedInCycle` 并更新 `dailyDate`。"
SYS = ("scheduler", "system")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.s = AlignStore(os.path.join(self.dir, "freehands.db"))
        self.rid = align.seed(self.s, PLAN)
        self.s.act(*SYS, "begin_alignment", requirement_id=self.rid)

    def tearDown(self):
        self.s.close()
        shutil.rmtree(self.dir)

    def session(self, role):
        token = self.s.act(*SYS, "begin_session", requirement_id=self.rid, agent=role, role=role,
                           purpose="align")["token"]
        return lambda action, **kw: self.s.act_session(token, action, **kw)

    def checks(self):
        return [c["id"] for c in self.s.checks("T-1")]

    def reviewer_pass(self, conflict=True, ambiguity=False):
        r = self.session("reviewer")
        for cid in self.checks():
            r("propose_criterion", check_id=cid, criterion=f"judge {cid} as the person meant it")
        if conflict:
            r("flag_point", kind="conflict", check_id="C-6", spec_quote=QUOTE,
              text="a phase that ended before midnight is settled after the reset: the 4th focus goes to a short break",
              proposal="settle every phase at the time it ended, then reset the day")
        if ambiguity:
            r("flag_point", kind="ambiguity", check_id="C-12", text="settings panel open, focus on a button",
              proposal="shortcuts off while the panel is open")
        r("finish_pass")
        return r


class Flow(Base):
    def test_work_waits_for_alignment(self):
        with self.assertRaisesRegex(RuleError, "still being aligned"):
            self.s.act(*SYS, "start_work", task_id="T-1")

    def test_reviewer_must_judge_every_check(self):
        r = self.session("reviewer")
        r("propose_criterion", check_id="C-1", criterion="open index.html from disk")
        with self.assertRaisesRegex(RuleError, "C-2"):
            r("finish_pass")

    def test_one_criterion_per_check(self):
        r = self.session("reviewer")
        r("propose_criterion", check_id="C-1", criterion="x")
        with self.assertRaisesRegex(RuleError, "one per check"):
            r("propose_criterion", check_id="C-1", criterion="y")

    def test_conflict_must_quote_the_spec(self):
        r = self.session("reviewer")
        with self.assertRaisesRegex(RuleError, "copy at least 8 characters"):
            r("flag_point", kind="conflict", check_id="C-6", spec_quote="先结算再清零", text="t", proposal="p")
        self.assertEqual(r("flag_point", kind="conflict", check_id="C-6", spec_quote=QUOTE, text="t",
                           proposal="p")["status"], "open")

    def test_full_flow_adopt_and_revise(self):
        self.reviewer_pass()
        p = self.session("planner")
        conflict = [x for x in p("get_plan")["points"] if x["kind"] == "conflict"][0]["id"]
        p("decide_point", point_id=conflict, decision="adopt", reply="the reviewer is right",
          criterion="a phase that ended before midnight counts for that day and its cycle; the reset follows")
        with self.assertRaisesRegex(RuleError, "revise_spec"):
            p("finish_pass")
        p("revise_spec", part="T-1", old=QUOTE, new="先按每个阶段实际结束的时刻结算到它所属的那一天，再归零。",
          reason="the reviewer's conflict", resolves=[conflict])
        self.assertEqual(p("finish_pass")["status"], "done")
        self.assertEqual(self.s.act(*SYS, "start_work", task_id="T-1")["status"], "in_progress")
        # Every check got a criterion: the reviewer's by default, the planner's where it decided.
        crit = {c["id"]: c.get("criteria") for c in self.s.act(*SYS, "get_task", task_id="T-1")["acceptance_checks"]}
        self.assertTrue(all(crit.values()))
        self.assertEqual(len(crit["C-6"]), 2)  # how C-6 is judged, and the adopted conflict beside it
        self.assertIn("before midnight", crit["C-6"][1])
        view = self.s.act(*SYS, "get_task", task_id="T-1")
        self.assertIn("实际结束的时刻", view["task"]["spec"])
        self.assertEqual(view["task"]["spec_revisions"][0]["rev"], 1)
        self.assertEqual(self.s._one("SELECT spec FROM spec_revisions WHERE task_id='T-1' AND rev=0")["spec"],
                         PLAN["tasks"][0]["spec"])

    def test_keep_needs_a_quote_and_the_reviewer_may_object_once(self):
        self.reviewer_pass()
        p = self.session("planner")
        conflict = [x for x in p("get_plan")["points"] if x["kind"] == "conflict"][0]["id"]
        with self.assertRaisesRegex(RuleError, "quote"):
            p("decide_point", point_id=conflict, decision="keep", reply="the spec is right", quote="my spec")
        p("decide_point", point_id=conflict, decision="keep", reply="the person asked only for a daily reset",
          quote="次日自动清零")
        self.assertEqual(p("finish_pass")["status"], "reviewer")
        r = self.session("reviewer")
        with self.assertRaisesRegex(RuleError, "only object"):
            r("flag_point", kind="ambiguity", check_id="C-9", text="t", proposal="p")
        r("object_point", point_id=conflict, reason="C-6 says the 4th focus goes to a long break")
        with self.assertRaisesRegex(RuleError, "once already"):
            r("object_point", point_id=conflict, reason="again")
        self.assertEqual(r("finish_pass")["status"], "planner")
        p = self.session("planner")
        p("decide_point", point_id=conflict, decision="keep", reply="final", quote="次日自动清零")
        self.assertEqual(p("finish_pass")["status"], "done")  # the planner's second pass is final

    def test_second_pass_without_objection_ends_it(self):
        self.reviewer_pass()
        p = self.session("planner")
        conflict = [x for x in p("get_plan")["points"] if x["kind"] == "conflict"][0]["id"]
        p("decide_point", point_id=conflict, decision="keep", reply="r", quote="次日自动清零")
        p("finish_pass")
        self.assertEqual(self.session("reviewer")("finish_pass")["status"], "done")

    def test_ask_person_waits_then_returns_to_the_planner(self):
        self.reviewer_pass()
        p = self.session("planner")
        conflict = [x for x in p("get_plan")["points"] if x["kind"] == "conflict"][0]["id"]
        with self.assertRaisesRegex(RuleError, "two options"):
            p("decide_point", point_id=conflict, decision="ask_person", reply="r", question="q", options=["a"])
        did = p("decide_point", point_id=conflict, decision="ask_person", reply="r",
                question="电脑睡过午夜时，昨晚完成的番茄算昨天还是今天？", options=["算昨天", "算今天"])["decision_id"]
        self.assertEqual(self.s._alignment(self.rid)["status"], "asking")
        with self.assertRaisesRegex(RuleError, "still being aligned"):
            self.s.act(*SYS, "start_work", task_id="T-1")
        self.s.act("person", "human", "answer_decision", decision_id=did, choice=0, note="算昨天")
        self.assertEqual(self.s._alignment(self.rid)["status"], "planner")
        p = self.session("planner")
        self.assertIn("算昨天", [a["note"] for a in p("get_plan")["human_answers"]])
        p("decide_point", point_id=conflict, decision="adopt", reply="the person said so")
        p("revise_spec", part="T-1", old=QUOTE, new="先结算再归零。", reason="the person's answer", resolves=[conflict])
        self.assertEqual(p("finish_pass")["status"], "done")

    def test_no_flags_means_no_planner_session(self):
        r = self.reviewer_pass(conflict=False)
        self.assertEqual(self.s._alignment(self.rid)["status"], "done")
        self.assertEqual(self.s.act(*SYS, "start_work", task_id="T-1")["status"], "in_progress")
        crit = [c.get("criteria") for c in self.s.act(*SYS, "get_task", task_id="T-1")["acceptance_checks"]]
        self.assertTrue(all(crit))

    def test_skip_for_a_small_plan(self):
        s2 = AlignStore(os.path.join(self.dir, "small.db"))
        rid = align.seed(s2, PLAN)
        s2.act(*SYS, "skip_alignment", requirement_id=rid, reason="small")
        self.assertEqual(s2.act(*SYS, "start_work", task_id="T-1")["status"], "in_progress")
        s2.close()


class Frozen(Base):
    def test_no_alignment_tool_can_touch_checks_or_summary(self):
        for name in align.TOOLS:
            props = align.TOOLS[name]["inputSchema"]["properties"]
            self.assertNotIn("summary", props, name)
            self.assertFalse({"files", "depends_on", "check_text"} & set(props), name)

    def test_a_moved_check_stops_the_alignment(self):
        r = self.session("reviewer")
        r("propose_criterion", check_id="C-1", criterion="x")
        self.s.db.execute("UPDATE checks SET text = text || '（改）' WHERE id = 'C-6'")  # any path, not an alignment tool
        with self.assertRaisesRegex(RuleError, "changed since the person approved"):
            r("propose_criterion", check_id="C-2", criterion="y")

    def test_criterion_never_replaces_the_check(self):
        self.reviewer_pass(conflict=False, ambiguity=True)
        p = self.session("planner")
        p("decide_point", point_id="A-14", decision="adopt", reply="yes")
        p("set_criterion", check_id="C-11", criterion="the stats on screen refresh within a second of midnight",
          reason="r")
        p("finish_pass")
        c11 = [c for c in self.s.act(*SYS, "get_task", task_id="T-1")["acceptance_checks"] if c["id"] == "C-11"][0]
        self.assertEqual(c11["text"], PLAN["tasks"][0]["checks"][10])
        self.assertEqual(len(c11["criteria"]), 1)  # the planner's own replaced the reviewer's base criterion
        self.assertIn("midnight", c11["criteria"][0])

    def test_revise_spec_is_an_exact_single_edit(self):
        self.reviewer_pass(conflict=False, ambiguity=True)
        p = self.session("planner")
        with self.assertRaisesRegex(RuleError, "found 0 times"):
            p("revise_spec", part="T-1", old="not in the spec", new="x", reason="r", resolves=[])
        with self.assertRaisesRegex(RuleError, "found [2-9]"):
            p("revise_spec", part="T-1", old="`status`", new="x", reason="r", resolves=[])


class Roles(Base):
    def test_reviewer_cannot_decide_and_planner_cannot_raise(self):
        r = self.session("reviewer")
        with self.assertRaisesRegex(RuleError, "may not"):
            r("revise_spec", part="T-1", old=QUOTE, new="x", reason="r", resolves=[])
        with self.assertRaisesRegex(RuleError, "may not"):
            r("set_criterion", check_id="C-1", criterion="x", reason="r")
        p = self.session("planner")
        with self.assertRaisesRegex(RuleError, "may not"):
            p("flag_point", kind="conflict", check_id="C-6", spec_quote=QUOTE, text="t", proposal="p")
        with self.assertRaisesRegex(RuleError, "not the planner's turn"):
            p("set_criterion", check_id="C-1", criterion="x", reason="r")

    def test_alignment_tools_need_an_alignment_session(self):
        token = self.s.act(*SYS, "begin_session", requirement_id=self.rid, agent="codex", role="reviewer",
                           purpose="review")["token"]
        with self.assertRaisesRegex(RuleError, "alignment session"):
            self.s.act_session(token, "propose_criterion", check_id="C-1", criterion="x")


class RealProbeRegressions(Base):
    """Two faults the first real run (align_probe.py, 2026-11-30) showed."""

    def test_two_points_on_one_check_both_hold(self):
        r = self.session("reviewer")
        for cid in self.checks():
            r("propose_criterion", check_id=cid, criterion=f"judge {cid}")
        a = r("flag_point", kind="conflict", check_id="C-11", spec_quote="每次加载及计时期间检查本地日期", text="idle page",
              proposal="check the date while idle too")["point_id"]
        b = r("flag_point", kind="conflict", check_id="C-11", spec_quote=QUOTE, text="settled after reset",
              proposal="settle at the time each phase ended")["point_id"]
        r("finish_pass")
        p = self.session("planner")
        for pid, old in ((a, "每次加载及计时期间检查本地日期"), (b, QUOTE)):
            p("decide_point", point_id=pid, decision="adopt", reply="yes")
            p("revise_spec", part="T-1", old=old, new=old + "（已对齐）", reason="r", resolves=[pid])
        self.assertEqual(p("finish_pass")["status"], "done")
        c11 = [c for c in self.s.act(*SYS, "get_task", task_id="T-1")["acceptance_checks"] if c["id"] == "C-11"][0]
        self.assertEqual(c11["criteria"], ["judge C-11", "check the date while idle too",
                                           "settle at the time each phase ended"])

    def test_alignment_sessions_are_not_stalls(self):
        for role in ("reviewer", "planner"):
            token = self.s.act(*SYS, "begin_session", requirement_id=self.rid, agent=role, role=role,
                               purpose="align")["token"]
            if role == "reviewer":
                for cid in self.checks():
                    self.s.act_session(token, "propose_criterion", check_id=cid, criterion="x")
                self.s.act_session(token, "flag_point", kind="ambiguity", check_id="C-12", text="t", proposal="p")
            else:
                self.s.act_session(token, "decide_point", point_id="A-14", decision="adopt", reply="yes")
            self.s.act_session(token, "finish_pass")
            ended = self.s.act(*SYS, "end_session", requirement_id=self.rid, token=token, ok=True)
            self.assertTrue(ended["progressed"], role)
            self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(self.rid))


class Prompts(unittest.TestCase):
    def test_fragments_reach_both_later_roles(self):
        self.assertIn("criteria", align.IMPLEMENT)
        self.assertIn("Judge the check by them", align.REVIEW)
        self.assertLess(align.REVIEW.index("criteria"), align.REVIEW.index("verify_fix"))

    def test_aligner_prompt_names_no_domain(self):
        # The probe must not be primed with the pomodoro's failure: no midnight, sleep or background here.
        own = align.ALIGN_REVIEW.replace(align.prompts.COMMON, "")
        for word in ("midnight", "asleep", "background", "午夜"):
            self.assertNotIn(word, own)


if __name__ == "__main__":
    unittest.main()
