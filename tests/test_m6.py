"""M6 (design 5.8, 7.3, section 13): a plan is a graph of parts, with the fake harness and no model.

    graph        a foundation reviewed first, three parts at once, one that sums them up, then one review
                 of the whole that sends work back, fixed on the requirement branch, merged, reported
    one          a plan of one part costs no session more than v0.1
    asks         a part waiting for a person stops only itself and what depends on it
    create_plan  every rule of 5.6's "建计划" row (D10's ownership rule included), all or nothing
    D11          a part's commits start from the requirement branch: what it depends on is in them
    tools        the planner is shown create_plan, never create_task

Run:  python3 -m unittest tests.test_m6 -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands import tools  # noqa: E402
from freehands.store import RuleError  # noqa: E402
from tests import scenarios  # noqa: E402
from tests.test_flow import FlowCase, git  # noqa: E402
from tests.test_m5 import most_at_once  # noqa: E402
from tests.test_rules import StoreCase  # noqa: E402

M = "fake:tests.test_m6:"


def part(name, files, deps=(), review_first=False, title=None):
    return {"name": name, "title": title or f"部分 {name}", "spec": f"Write {', '.join(files)}.", "files": list(files),
            "checks": [f"{files[0]} exists.", f"{files[0]} says done."], "depends_on": list(deps),
            "review_first": review_first}


PLANS = {
    "graph": [part("base", ["base.py"], review_first=True, title="数据和接口"),
              part("a", ["a.py"], ["base"], title="模型 A"), part("b", ["b.py"], ["base"], title="模型 B"),
              part("c", ["c.py"], ["base"], title="统计检验"),
              part("top", ["top.py"], ["a", "b", "c"], title="报告和交付包")],
    "one": [part("only", ["only.py"], title="唯一的部分")],
    "cross": [part("first", ["x.py"]), part("second", ["y.py"], ["first"])],
}


# --- scripted agents ----------------------------------------------------------------------------

def planner(agent) -> str:
    if agent.purpose == "plan":
        agent.call("get_requirement")
        result = agent.call("create_plan", summary="先搭好数据和接口；然后三部分同时写；最后汇总，整体检查一遍再交给你。",
                            tasks=PLANS[os.environ.get("FH_PLAN", "graph")])
        return str(len(result["parts"]))
    return scenarios.planner(agent)  # rulings and the report as in v0.1


def implementer(agent) -> str:
    """Writes its files; records whether the code of the parts it depends on is already in its worktree.
    The integration implementer fixes each open defect in the file it names. FH_ASK_ON=<file>: the first
    session of the part that owns it leaves the planner a note that only the person can decide, instead."""
    view = agent.call("get_task")
    task = view["task"]
    evidence = os.environ.get("FH_EVIDENCE")
    if evidence:
        with open(evidence, "a") as f:
            f.write(json.dumps({"task": task["id"], "cwd": agent.cwd, "deps_present": [
                os.path.exists(os.path.join(agent.cwd, p)) for d in view.get("depends_on_parts", []) for p in d["files"]]})
                    + "\n")
    if "parts" not in view and os.environ.get("FH_ASK_ON") in task["files"] and not view["human_answers"]:
        agent.call("leave_note", kind="person", text="这一部分要用哪种算法？只有人知道。")
        return "left a note"
    time.sleep(float(os.environ.get("FH_SLOW", "0")))
    for d in view["defects"]:
        if d["status"] == "open":
            agent.write(d["file"], agent.read(d["file"]) + "# fixed\n")
            agent.call("mark_fixed", defect_id=d["id"], note="fixed")
    if "parts" not in view:  # a part writes its own files; the integration only fixes
        for name in task["files"]:
            agent.write(name, f"# {task['id']} done\n")
    agent.call("submit_change", summary="done")
    return "submitted"


def reviewer(agent) -> str:
    """A review_first part passes. The whole: round 0 files a defect on top.py; later rounds verify and pass.
    Before work starts (design 5.10) it checks the plan and raises nothing."""
    if agent.purpose == "align":
        agent.call("get_requirement")
        agent.call("finish_alignment")
        return "nothing to raise"
    view = agent.call("get_task")
    for d in view["defects"]:
        if d["status"] == "fixed":
            agent.call("verify_fix", defect_id=d["id"], passed="# fixed" in agent.read(d["file"]), note="checked")
    if "parts" in view and view["task"]["round"] == 0 and "top.py" in view["task"]["files"]:
        check = view["acceptance_checks"][-1]["id"]
        agent.call("report_defect", check_id=check, file="top.py", summary="top.py misses the summary line")
        agent.call("finish_review", verdict="request_changes")
        return "changes requested"
    agent.call("finish_review", verdict="approve")
    return "approved"


# --- flows --------------------------------------------------------------------------------------

class PlanFlow(FlowCase):
    def init(self, **harness):
        super().init(planner=M + "planner", implementer=M + "implementer", reviewer=M + "reviewer")

    def planned_and_approved(self) -> None:
        code, out = self.cli("submit", "做一个小项目，分几部分。")
        self.assertEqual(code, 0, out)
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.cli("approve", "R-1")[0], 0)

    def accept_all(self) -> tuple[int, str]:
        """Direction 3 (design 5.9, C11): a delivered plan waits for the person. Accept each, run again."""
        for r in self.store().requirements():
            if r["status"] == "awaiting_acceptance":
                self.assertEqual(self.cli("accept", r["id"])[0], 0)
        return self.run_fh()

    def evidence(self) -> list[dict]:
        with open(os.environ["FH_EVIDENCE"]) as f:
            return [json.loads(line) for line in f]


class Graph(PlanFlow):
    SHARED = True

    def build(self):
        os.environ["FH_SLOW"] = "0.8"
        os.environ["FH_EVIDENCE"] = os.path.join(self.tmp, "evidence.jsonl")
        self.planned_and_approved()
        first, out = self.run_fh()
        assert first == 3, out  # delivered, waiting for the person to accept it
        self.code, more = self.accept_all()
        self.out = out + more

    def test_it_is_delivered_with_every_part_on_main(self):
        self.assertEqual(self.code, 0, self.out)
        store = self.store()
        self.assertEqual(store.requirement("R-1")["status"], "delivered")
        self.assertLessEqual({"base.py", "a.py", "b.py", "c.py", "top.py"}, set(self.main_files()))
        self.assertIn("# fixed", self.main_file("top.py"))  # the integration's fix reached main

    def test_the_three_middle_parts_ran_at_once(self):
        store = self.store()
        spans = [(s["started"], s["ended"]) for s in store.sessions()
                 if s["purpose"] == "implement" and s["task_id"] in ("T-2", "T-3", "T-4")]
        self.assertEqual(most_at_once(spans), 3)

    def test_each_part_found_the_code_it_depends_on_in_its_worktree(self):
        seen = {e["task"]: e["deps_present"] for e in self.evidence() if e["task"] != "T-6"}
        self.assertEqual(seen["T-1"], [])
        for tid in ("T-2", "T-3", "T-4", "T-5"):
            self.assertTrue(seen[tid] and all(seen[tid]), (tid, seen[tid]))

    def test_the_foundation_was_reviewed_before_anything_started_on_it(self):
        store = self.store()
        review = next(s for s in store.sessions() if s["purpose"] == "review" and s["task_id"] == "T-1")
        later = [s for s in store.sessions() if s["purpose"] == "implement" and s["task_id"] in ("T-2", "T-3", "T-4")]
        self.assertTrue(all(s["started"] >= review["ended"] for s in later))
        others = [s for s in store.sessions() if s["purpose"] == "review" and s["task_id"] in ("T-2", "T-3", "T-4", "T-5")]
        self.assertEqual(others, [], "parts without review_first are reviewed with the whole, not alone")

    def test_one_integration_task_reviewed_the_whole_and_reworked_on_the_requirement_branch(self):
        store = self.store()
        integ = store.task("T-6")
        self.assertEqual((integ["kind"], integ["title"], integ["status"], integ["round"]),
                         ("integration", "整体检查", "merged", 1))
        self.assertEqual(sorted(json.loads(integ["files"])), ["a.py", "b.py", "base.py", "c.py", "top.py"])
        rework = [e for e in self.evidence() if e["task"] == "T-6"]
        self.assertEqual(len(rework), 1)
        self.assertEqual(os.path.realpath(rework[0]["cwd"]), os.path.realpath(os.path.join(self.home, "worktrees", "impl-R-1")))
        changes = store._all("SELECT * FROM changes WHERE task_id = 'T-6' ORDER BY id")
        self.assertEqual([c["author"] for c in changes], ["system", "fake"])
        req_branch = self.branch("R-1")
        for c in changes:
            self.assertEqual(subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", c["sha"], req_branch]
                                            ).returncode, 0)

    def test_parts_merged_into_the_requirement_branch_and_it_into_main(self):
        req_branch = self.branch("R-1")
        for tid in ("T-1", "T-2", "T-3", "T-4", "T-5"):
            self.assertEqual(subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", self.branch(tid),
                                             req_branch]).returncode, 0, tid)
        self.assertEqual(subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", req_branch, "main"]
                                        ).returncode, 0)

    def test_every_commit_a_part_made_holds_the_parts_it_depends_on(self):
        """D11: commits start from the requirement branch, so nothing a part depends on vanishes from it."""
        store = self.store()
        for tid, needs in (("T-2", ["base.py"]), ("T-5", ["base.py", "a.py", "b.py", "c.py"])):
            for c in store._all("SELECT sha FROM changes WHERE task_id = ?", tid):
                held = git(self.repo, "ls-tree", "-r", "--name-only", c["sha"]).split()
                self.assertLessEqual(set(needs), set(held), tid)

    def test_no_worktree_is_left(self):
        left = [os.path.basename(w) for w in self.worktrees()]
        self.assertEqual([w for w in left if w.startswith(("impl-", "review-"))], [], left)

    def test_sessions(self):
        purposes = [s["purpose"] for s in self.store().sessions()]
        # the conversation (nothing asked), plan; 5 parts; the foundation's review; the whole's review, rework,
        # review; report
        self.assertEqual(sorted(purposes), sorted(["converse", "plan", "align"] + ["implement"] * 5 + ["review"]
                                                  + ["review", "implement", "review"] + ["report"]))


class CrossingPlans(PlanFlow):
    def test_two_plans_whose_parts_cross_each_others_files_both_deliver(self):
        """The review's deadlock: R-1's A owns x.py and B y.py; R-2's C owns y.py and D x.py. R-2 is approved
        first. Gated per requirement, R-1 waits for R-2 to reach main, then starts from it."""
        os.environ["FH_PLAN"] = "cross"
        self.cli("config", "gate", "on")  # the gate is what this tests; off by default since direction 3 (C14)
        self.cli("submit", "第一个计划。")
        self.cli("submit", "第二个计划。")
        self.assertEqual(self.run_fh()[0], 3)
        store = self.store()
        r2_parts = [t["id"] for t in store._active_tasks("R-2")]
        store.db.execute("UPDATE tasks SET files = ? WHERE id = ?", (json.dumps(["y.py"]), r2_parts[0]))
        store.db.execute("UPDATE tasks SET files = ? WHERE id = ?", (json.dumps(["x.py"]), r2_parts[1]))
        self.assertEqual(self.cli("approve", "R-2")[0], 0)
        self.assertEqual(self.cli("approve", "R-1")[0], 0)
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.accept_all()[0], 0)
        self.assertRegex(out, r"R-\d waits for R-\d to reach main")  # one goes first, whole; the other after it
        self.assertEqual([r["status"] for r in self.store().requirements()], ["delivered", "delivered"])
        self.assertNotIn("git failed", out)


class OnePart(PlanFlow):
    def test_a_one_part_plan_costs_no_session_more_than_v01(self):
        os.environ["FH_PLAN"] = "one"
        self.planned_and_approved()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        code, out = self.accept_all()
        self.assertEqual(code, 0, out)
        # Two sessions more than v0.1: the planner's turn in the conversation before the plan (design 5.13), where
        # it says the direction is settled, and the plan check before work starts (5.10), with nothing raised.
        self.assertEqual([s["purpose"] for s in self.store().sessions()],
                         ["converse", "plan", "align", "implement", "review", "report"])
        self.assertIn("only.py", self.main_files())


class PartAsks(PlanFlow):
    def test_a_part_waiting_for_a_person_stops_only_itself_and_what_depends_on_it(self):
        os.environ.update(FH_ASK_ON="b.py", FH_RULING_MODE="escalate")  # the planner puts the note to the person
        self.planned_and_approved()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        store = self.store()
        status = {t["id"]: t["status"] for t in store._active_tasks("R-1")}
        self.assertEqual(status, {"T-1": "merged", "T-2": "merged", "T-3": "noted", "T-4": "merged",
                                  "T-5": "todo"}, "the unrelated parts went on; the one after it and the whole wait")
        d = store.open_decision("R-1")
        self.assertEqual((d["task_id"], d["role"]), ("T-3", "planner"))
        self.assertEqual(self.cli("answer", d["id"], "0")[0], 0)
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        code, out = self.accept_all()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")


# --- the store's rules for a plan -----------------------------------------------------------------

class CreatePlan(StoreCase):
    def plan_of(self, *parts, rid=None, summary="说明"):
        rid = rid or self.submit()
        return rid, self.do("planner", "create_plan", requirement_id=rid, summary=summary, tasks=list(parts))

    def refusal(self, *parts, **kw) -> str:
        rid = self.submit()
        with self.assertRaises(RuleError) as caught:
            self.do("planner", "create_plan", requirement_id=rid, summary=kw.get("summary", "说明"), tasks=list(parts))
        self.assertEqual(self.s._active_tasks(rid), [], "a refused plan creates nothing")
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        return str(caught.exception)

    def test_the_58_example_is_accepted_with_its_dependencies(self):
        rid, made = self.plan_of(*PLANS["graph"])
        ids = made["parts"]
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")
        self.assertEqual(self.s.requirement(rid)["summary"], "说明")
        top = self.s.task(ids["top"])
        self.assertEqual(json.loads(top["depends_on"]), [ids["a"], ids["b"], ids["c"]])
        self.assertTrue(self.s.task(ids["base"])["review_first"])
        self.assertEqual(top["kind"], "dev")

    def test_refusals_name_what_to_change(self):
        cases = {
            "depends on nope, which is not a part": [part("x", ["x.py"], ["nope"])],
            "depends on itself": [part("x", ["x.py"], ["x"])],
            "go round in a circle": [part("x", ["x.py"], ["z"]), part("y", ["y.py"], ["x"]), part("z", ["z.py"], ["y"])],
            "two parts are named x": [part("x", ["x.py"]), part("x", ["y.py"])],
            "needs at least two acceptance checks": [dict(part("x", ["x.py"]), checks=["only one"])],
            "needs a `title`": [dict(part("x", ["x.py"]), title=" ")],
        }
        for expected, parts in cases.items():
            with self.subTest(expected):
                self.assertIn(expected, self.refusal(*parts))

    def test_files_are_a_hint_and_refuse_nothing(self):
        # v0.12, stage 0 (design 5.2). Each of these was refused until then (D10's ownership rule): two parts on
        # one place, a file that is also a directory, names that differ only in case, no files at all, a path
        # outside the repository. What two parts both change is merged, or resolved by a session of its own (7.3).
        cases = {
            "the same file": [part("x", ["api.py"]), part("y", ["api.py"])],
            "a directory and a file in it": [part("x", ["pkg/"]), part("y", ["pkg/x.py"])],
            "a file that is also a directory": [part("x", ["pkg"]), part("y", ["pkg/x.py"])],
            "case only": [part("x", ["Config.py"]), part("y", ["config.py"])],
            "case only, in one part": [part("x", ["app.py", "App.py"])],
            "no files": [dict(part("x", ["x.py"]), files=[])],
            "no `files` key": [{k: v for k, v in part("x", ["x.py"]).items() if k != "files"}],
            "outside the repository": [part("x", ["../x.py", "x.py"])],
        }
        for what, parts in cases.items():
            with self.subTest(what):
                rid, made = self.plan_of(*parts)
                self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")
        self.assertEqual(json.loads(self.s.task(made["parts"]["x"])["files"]), ["x.py"], "the bad entry is dropped")

    def test_every_problem_is_said_at_once(self):
        text = self.refusal(dict(part("x", ["api.py"], ["nope"]), checks=["only one"]), part("y", ["api.py"]))
        self.assertIn("nope", text)
        self.assertIn("needs at least two acceptance checks", text)

    def test_preconditions(self):
        rid, _ = self.plan_of(part("x", ["x.py"]))
        with self.assertRaisesRegex(RuleError, "only while it is `draft`"):
            self.do("planner", "create_plan", requirement_id=rid, summary="s", tasks=[part("y", ["y.py"])])
        other = self.submit("另一个")
        self.do("system", "escalate", requirement_id=other, question="哪个？", options=["甲", "乙"])
        with self.assertRaisesRegex(RuleError, "still open"):
            self.do("planner", "create_plan", requirement_id=other, summary="s", tasks=[part("y", ["y.py"])])
        self.assertIn("summary", self.refusal(part("x", ["x.py"]), summary=" "))

    def approved_graph(self):
        rid, made = self.plan_of(*PLANS["graph"])
        self.do("human", "approve_plan", requirement_id=rid)
        return rid, made["parts"]

    def test_a_part_starts_only_once_what_it_depends_on_is_merged(self):
        rid, ids = self.approved_graph()
        with self.assertRaisesRegex(RuleError, "waits for the parts it depends on"):
            self.do("system", "start_work", task_id=ids["a"])
        self.do("system", "start_work", task_id=ids["base"])
        self.do("implementer", "submit_change", task_id=ids["base"], summary="base")
        self.assertEqual(self.do("system", "record_change", task_id=ids["base"], sha="s1", author="dsh")["status"],
                         "in_review")  # review_first
        self.do("reviewer", "finish_review", task_id=ids["base"], verdict="approve")
        self.do("system", "merge", task_id=ids["base"])
        self.do("system", "start_work", task_id=ids["a"])
        self.do("implementer", "submit_change", task_id=ids["a"], summary="a")
        self.assertEqual(self.do("system", "record_change", task_id=ids["a"], sha="s2", author="dsh")["status"],
                         "developed")  # no review of its own
        self.assertEqual(self.do("system", "merge", task_id=ids["a"])["status"], "merged")

    def test_the_integration_task_comes_only_after_every_part_and_answers_to_every_check(self):
        rid, ids = self.approved_graph()
        with self.assertRaisesRegex(RuleError, "not merged"):
            self.do("system", "create_integration", requirement_id=rid, sha="x")
        for name in ("base", "a", "b", "c", "top"):
            self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (ids[name],))
        made = self.do("system", "create_integration", requirement_id=rid, sha="abc")
        with self.assertRaisesRegex(RuleError, "already has"):
            self.do("system", "create_integration", requirement_id=rid, sha="abc")
        view = self.do("system", "get_task", task_id=made["task_id"])
        self.assertEqual(len(view["acceptance_checks"]), 10)  # every part's two checks
        self.assertEqual(len(view["parts"]), 5)
        self.assertEqual(view["latest_change"]["sha"], "abc")
        top_check = [c for c in view["acceptance_checks"] if "top.py" in c["text"]][0]["id"]
        defect = self.do("reviewer", "report_defect", task_id=made["task_id"], check_id=top_check, file="a.py",
                         summary="a.py and top.py do not agree")  # a part's check, another part's file: the whole's
        self.assertTrue(defect["defect_id"])

    def test_a_part_sees_what_it_builds_on_and_who_owns_the_rest(self):
        rid, ids = self.approved_graph()
        view = self.do("system", "get_task", task_id=ids["top"])
        self.assertEqual([p["title"] for p in view["depends_on_parts"]], ["模型 A", "模型 B", "统计检验"])
        self.assertEqual(len(view["other_parts"]), 4)
        self.assertNotIn("spec", view["other_parts"][0])  # only titles and files of the rest

    def test_two_parts_may_ask_a_person_at_once_but_not_twice_each(self):
        rid, ids = self.approved_graph()
        for name in ("base",):
            self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (ids[name],))
        for name in ("a", "b"):
            self.do("system", "start_work", task_id=ids[name])
            self.do("planner", "escalate", task_id=ids[name], question=f"{name}？", options=["是", "否"])
        self.assertEqual(len([d for d in self.s.decisions(rid) if d["status"] == "open"]), 2)
        self.s.db.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (ids["a"],))
        with self.assertRaisesRegex(RuleError, "already waiting"):
            self.do("planner", "escalate", task_id=ids["a"], question="又一个？", options=["是", "否"])

    def test_the_page_says_only_the_stage_while_parts_are_written_at_once(self):
        from freehands.web import timeline
        rid, ids = self.approved_graph()
        self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (ids["base"],))
        for name in ("a", "b"):
            self.do("system", "start_work", task_id=ids[name])
            self.do("system", "begin_session", requirement_id=rid, task_id=ids[name], agent="dsh",
                    role="implementer", purpose="implement")
        items = timeline.conversation(self.s, rid)
        working = [i for i in items if i["kind"] == "working"]
        # 2026-11-29: the person sees the stage, not which parts run or start (they are in the work log).
        self.assertEqual(working[0]["doing"], "写代码")
        self.assertEqual([i["kind"] for i in items if i["who"] == "freehands"], ["plan", "working"])
        self.assertNotIn("模型 A", json.dumps(items, ensure_ascii=False))

    def test_a_report_needs_the_whole_reviewed_and_merged(self):
        rid, ids = self.approved_graph()
        for name in ids:
            self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (ids[name],))
        with self.assertRaisesRegex(RuleError, "not been reviewed and merged"):
            self.do("planner", "write_report", requirement_id=rid, text="交付了")

    def test_the_integration_task_sees_what_the_person_answered_on_a_part(self):
        rid, ids = self.approved_graph()
        self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (ids["base"],))
        self.do("system", "start_work", task_id=ids["a"])
        did = self.do("planner", "escalate", task_id=ids["a"], question="日期用哪种格式？", options=["ISO", "美式"])["decision_id"]
        self.do("human", "answer_decision", decision_id=did, choice=0, note="ISO 8601")
        for name in ids:
            self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (ids[name],))
        made = self.do("system", "create_integration", requirement_id=rid, sha="abc")
        notes = [a["note"] for a in self.do("system", "get_task", task_id=made["task_id"])["human_answers"]]
        self.assertIn("ISO 8601", notes)

    def test_a_list_of_objects_is_named_so_in_a_refusal(self):
        rid = self.submit()
        with self.assertRaisesRegex(RuleError, "a list of objects"):
            self.do("planner", "create_plan", requirement_id=rid, summary="s", tasks="[{...}]")

    def test_the_rail_shows_the_plan_not_its_last_part(self):
        from freehands.web import timeline
        rid, ids = self.approved_graph()
        self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (ids["base"],))
        self.do("system", "start_work", task_id=ids["a"])
        row = next(r for r in timeline.summary(self.s) if r["id"] == rid)
        self.assertEqual((row["task"]["status"], row["task"]["parts"], row["task"]["parts_done"]), ("in_progress", 5, 1))

    def test_the_planner_is_shown_create_plan_and_may_still_call_create_task(self):
        self.assertIn("create_plan", tools.tools_for("planner", "plan"))
        self.assertNotIn("create_task", tools.tools_for("planner", "plan"))
        self.assertIn("create_task", tools.callable_for("planner", "plan"))


if __name__ == "__main__":
    unittest.main()
