"""v0.12, stage 0 (design 5.2, 5.8, 7.3): a plan's file list is a hint, and a conflict between two parts is
resolved by a session of its own. With the fake harness and no model.

    Unlisted        an implementer also changes a test file its part did not list: the file is in the delivery, and
                    the change says what it touched that the plan did not name and what the commit left out; a
                    reviewer files a defect in a file no part listed
    PartsConflict   two parts built at once change the same line: the second to be merged goes back to its own
                    worktree with the requirement branch merged in, a resolve session sees what each side was
                    doing, resolves it (and changes one more file), the part is merged, the whole is reviewed, and
                    the requirement waits for acceptance. The person was never asked.
    Fallback        markers left, or a resolver that gives up: a question to the person (stage 0's way out)
    ReviewedPart    a part with a review of its own is reviewed again after its conflict is resolved
    Rules           the store: a plan without files, two parts naming one place, a defect in any file, a conflict
                    recorded on a part, stores made before this stage
    Git             gitops on its own: the hygiene filter, a conflict told from another failure, who is on the
                    other side, what a resolved merge changed
    Words           the prompts and tool descriptions no longer say that only a task's own files are committed

Run:  python3 -m unittest tests.test_v012_stage0 -v
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands import gitops, prompts, tools  # noqa: E402
from freehands.store import AWAITING, RuleError, Store  # noqa: E402
from tests import scenarios  # noqa: E402
from tests.test_flow import FlowCase, git  # noqa: E402
from tests.test_rules import StoreCase  # noqa: E402

M = "fake:tests.test_v012_stage0:"
REGISTRY = '# the languages the app speaks\nLANGS = ["en"]\nDEFAULT = "en"\n'
TEST = 'from registry import LANGS\nEXPECTED = ["en"]\n\n\ndef test_langs():\n    assert LANGS == EXPECTED\n'
GREETING = {"fr": "bonjour", "de": "hallo"}
TITLE = {"fr": "加上法语", "de": "加上德语"}


def lang_part(code: str, review_first: bool = False) -> dict:
    """A part that adds one language. Its `files` name its own module only: nobody lists registry.py or the test."""
    return {"name": code, "title": TITLE[code],
            "spec": f'Add {code}.py with GREETING = {GREETING[code]!r}, and add "{code}" to LANGS in registry.py.',
            "files": [f"{code}.py"], "checks": [f"{code}.py exists and greets.", f"LANGS includes {code}."],
            "depends_on": [], "review_first": review_first}


PLANS = {"one": [lang_part("fr")], "two": [lang_part("fr"), lang_part("de")],
         "reviewed": [lang_part("fr", True), lang_part("de", True)]}


# --- scripted agents ----------------------------------------------------------------------------

def evidence(agent, what: dict) -> None:
    path = os.environ.get("FH_EVIDENCE")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"purpose": agent.purpose, **what}, ensure_ascii=False) + "\n")


def planner(agent) -> str:
    if agent.purpose == "plan":
        agent.call("get_requirement")
        made = agent.call("create_plan", summary="做完之后多出法语和德语两种问候。", tasks=PLANS[os.environ.get("FH_PLAN", "two")])
        return str(len(made["parts"]))
    return scenarios.planner(agent)  # the report


def union(*blocks: str) -> list[str]:
    found = [x for block in blocks for x in re.findall(r'"([a-z]{2})"', block)]
    return sorted(dict.fromkeys(found), key=["en", "fr", "de"].index)


def resolve(agent, view) -> str:
    """The resolve session: keeps both sides' languages in registry.py, and updates the test that lists them all,
    which is not conflicted and which no part listed. FH_RESOLVE: resolve (default) | markers | giveup."""
    conflict = view["merge_conflict"]
    evidence(agent, {"task": view["task"]["id"], "merge_conflict": conflict})
    mode = os.environ.get("FH_RESOLVE", "resolve")
    if mode == "giveup":
        agent.call("escalate", question="两边的改动没法同时保留，要保留哪一边？", options=["保留法语", "保留德语"])
        return "asked"
    if mode == "resolve":
        text = agent.read("registry.py")
        hunk = re.search(r"<<<<<<< .*?\n(.*?)=======\n(.*?)>>>>>>> .*?\n", text, re.S)
        langs = union(hunk.group(1), hunk.group(2))
        listed = "[" + ", ".join(f'"{x}"' for x in langs) + "]"
        agent.write("registry.py", text[:hunk.start()] + f"LANGS = {listed}\n" + text[hunk.end():])
        agent.write("tests/test_registry.py", re.sub(r"EXPECTED = \[.*?\]", f"EXPECTED = {listed}",
                                                     agent.read("tests/test_registry.py")))
        agent.write("resolve.log", "what I tried\n")
    agent.call("submit_change", summary="kept both sides' languages")
    return "resolved"


def implementer(agent) -> str:
    view = agent.call("get_task")
    task = view["task"]
    if agent.purpose == "resolve":
        return resolve(agent, view)
    if "parts" in view:  # the integration task: fix each defect in the file it names, whichever file that is
        for d in view["defects"]:
            if d["status"] == "open":
                old = agent.read(d["file"]) if os.path.exists(os.path.join(agent.cwd, d["file"])) else ""
                agent.write(d["file"], old + f"# fixed {d['id']}\n")
                agent.call("mark_fixed", defect_id=d["id"], note="fixed")
        agent.call("submit_change", summary="fixed what the review of the whole found")
        return "fixed"
    lang = "fr" if "法语" in task["title"] else "de"
    agent.write(f"{lang}.py", f"GREETING = {GREETING[lang]!r}\n")
    agent.write("registry.py", agent.read("registry.py").replace('LANGS = ["en"]', f'LANGS = ["en", "{lang}"]'))
    if os.environ.get("FH_IMPL") == "extra":
        # What the part needs beyond the files the plan named for it, and the litter of a test run.
        agent.write("tests/test_registry.py", agent.read("tests/test_registry.py").replace(
            'EXPECTED = ["en"]', f'EXPECTED = ["en", "{lang}"]'))
        agent.write("fixtures/run.log", "a log the project keeps in git, updated\n")
        agent.write("debug.log", "scratch\n")
        agent.write(".pytest_cache/lastfailed", "{}\n")
        agent.write("dump.bin", "x" * (gitops.SMALL_FILE + 1))
    agent.call("submit_change", summary=f"added {lang}: its module and its entry in LANGS")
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
    if os.environ.get("FH_REVIEW") == "readme" and "parts" in view and not view["defects"] \
            and not os.path.exists(os.path.join(agent.cwd, "README.md")):
        # A defect in a file no part of the plan listed.
        agent.call("report_defect", check_id=view["acceptance_checks"][0]["id"], file="README.md",
                   summary="README.md does not say that French is available")
        agent.call("finish_review", verdict="request_changes")
        return "sent back"
    agent.call("finish_review", verdict="approve")
    return "approved"


# --- flows --------------------------------------------------------------------------------------

class Flow(FlowCase):
    def init(self, **harness):
        super().init(planner=M + "planner", implementer=M + "implementer", reviewer=M + "reviewer")
        for path, body in (("registry.py", REGISTRY), ("tests/test_registry.py", TEST),
                           ("fixtures/run.log", "a log the project keeps in git\n")):
            full = os.path.join(self.repo, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(body)
        gitops.git(self.repo, "add", "-A", "-f")
        gitops.git(self.repo, *gitops.NO_HOOKS, "commit", "-q", "-m", "the project before the requirement")
        os.environ["FH_EVIDENCE"] = self.evidence_path = os.path.join(self.tmp, "evidence.jsonl")

    def ok(self, *argv) -> str:
        code, out = self.cli(*argv)
        self.assertEqual(code, 0, out)
        return out

    def run_to(self, code: int) -> str:
        got, out = self.run_fh()
        self.assertEqual(got, code, out)
        return out

    def start(self, plan: str, **env) -> str:
        """Submit, plan, approve, and run until the scheduler stops. Returns its output."""
        os.environ.update(FH_PLAN=plan, **env)
        self.ok("submit", "让问候支持法语和德语。")
        self.run_to(3)
        self.ok("approve", "R-1")
        return self.run_to(3)

    def seen(self, purpose: str) -> list[dict]:
        if not os.path.exists(self.evidence_path):
            return []
        with open(self.evidence_path, encoding="utf-8") as f:
            return [e for e in map(json.loads, f) if e["purpose"] == purpose]

    def conflicts(self) -> list[dict]:
        return [json.loads(e["detail"]) for e in self.events("record_conflict", ok=True)]

    def sessions_of(self, tid: str) -> list[str]:
        return [s["purpose"] for s in self.store().sessions("R-1") if s["task_id"] == tid]

    def changes(self, tid: str) -> list[dict]:
        return self.store()._all("SELECT * FROM changes WHERE task_id = ? ORDER BY CAST(SUBSTR(id, 4) AS INTEGER)", tid)


class Unlisted(Flow):
    SHARED = True

    def build(self):
        self.out = self.start("one", FH_IMPL="extra", FH_REVIEW="readme")

    def test_it_is_delivered_and_nobody_was_asked(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(s.decisions("R-1"), [])

    def test_the_test_file_the_part_did_not_list_is_in_the_delivery(self):
        self.assertIn('EXPECTED = ["en", "fr"]', self.main_file("tests/test_registry.py"))
        self.assertIn('LANGS = ["en", "fr"]', self.main_file("registry.py"))

    def test_the_change_says_what_it_touched_that_the_plan_did_not_name(self):
        change = self.changes("T-1")[0]
        self.assertEqual(json.loads(change["unplanned"]), ["fixtures/run.log", "registry.py", "tests/test_registry.py"])
        self.assertIn("changed though the plan did not name them", self.out)

    def test_new_caches_logs_and_big_files_are_left_out_and_said_so(self):
        change = self.changes("T-1")[0]
        self.assertEqual(sorted(json.loads(change["ignored"])), [".pytest_cache/lastfailed", "debug.log", "dump.bin"])
        for path in (".pytest_cache/lastfailed", "debug.log", "dump.bin"):
            self.assertNotIn(path, self.main_files())
        self.assertIn("not committed (caches, logs, big files)", self.out)

    def test_a_change_to_a_log_git_already_has_is_committed(self):
        self.assertEqual(self.main_file("fixtures/run.log"), "a log the project keeps in git, updated")

    def test_the_task_still_shows_the_hint_and_what_went_beyond_it(self):
        view = self.store().act("scheduler", "system", "get_task", task_id="T-1")
        self.assertEqual(view["task"]["files"], ["fr.py"])
        self.assertEqual(view["latest_change"]["unplanned_paths"],
                         ["fixtures/run.log", "registry.py", "tests/test_registry.py"])
        self.assertEqual(sorted(view["latest_change"]["ignored_paths"]),
                         [".pytest_cache/lastfailed", "debug.log", "dump.bin"])

    def test_a_reviewer_files_a_defect_in_a_file_no_part_listed(self):
        self.assertEqual(self.events("report_defect", ok=False), [])
        filed = [json.loads(e["detail"])["args"]["file"] for e in self.events("report_defect", ok=True)]
        self.assertEqual(filed, ["README.md"])
        self.assertIn("# fixed D-1", self.main_file("README.md"))
        self.assertEqual([d["status"] for d in self.store().defects()], ["closed"])

    def test_nothing_was_refused(self):
        self.assertEqual([e["action"] for e in self.store().events() if not e["ok"]], [])


class PartsConflict(Flow):
    SHARED = True

    def build(self):
        self.out = self.start("two")
        (self.conflict,) = self.conflicts()
        self.part = self.conflict["task"]
        self.other = "T-1" if self.part == "T-2" else "T-2"

    def test_it_reaches_acceptance_and_the_person_was_never_asked(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(s.decisions("R-1"), [], "no question to the person")
        self.assertEqual([e["action"] for e in s.events() if not e["ok"]], [])

    def test_the_conflict_is_recorded_on_the_part_with_the_other_side(self):
        self.assertEqual(self.conflict["args"]["files"], ["registry.py"])
        self.assertEqual(self.conflict["result"]["conflict_with"], [self.other])
        self.assertIn(f"merging {self.part} into", self.out)
        self.assertIn(f"the other side: {self.other}", self.out)

    def test_one_resolve_session_on_that_part_then_the_review_of_the_whole(self):
        self.assertEqual(self.sessions_of(self.part), ["implement", "resolve"])
        self.assertEqual(self.sessions_of(self.other), ["implement"])
        purposes = [p for p in self.purposes() if p != "align"]
        self.assertEqual(purposes[:1] + purposes[3:], ["plan", "resolve", "review", "report"], purposes)

    def test_the_resolver_saw_the_files_and_what_each_side_was_doing(self):
        (saw,) = self.seen("resolve")
        mc = saw["merge_conflict"]
        mine, theirs = ("fr", "de") if self.part == "T-1" else ("de", "fr")
        self.assertEqual(mc["files"], ["registry.py"])
        self.assertEqual(mc["this_part"], {"title": TITLE[mine], "spec": lang_part(mine)["spec"],
                                           "commits": [f"added {mine}: its module and its entry in LANGS"]})
        self.assertEqual(mc["other_side"], [{"title": TITLE[theirs], "spec": lang_part(theirs)["spec"],
                                             "commits": [f"added {theirs}: its module and its entry in LANGS"]}])
        self.assertIn("both sides", mc["how"])
        self.assertNotIn("merged_meanwhile", mc)

    def test_both_sides_are_in_main_with_no_marker_left(self):
        registry = self.main_file("registry.py")
        self.assertIn('LANGS = ["en", "fr", "de"]', registry)
        self.assertNotIn("<<<<<<<", registry)
        self.assertLessEqual({"fr.py", "de.py"}, set(self.main_files()))

    def test_the_file_the_resolver_changed_beyond_the_conflict_is_in_the_delivery(self):
        self.assertIn('EXPECTED = ["en", "fr", "de"]', self.main_file("tests/test_registry.py"))
        resolution = self.changes(self.part)[-1]
        self.assertEqual(json.loads(resolution["unplanned"]), ["tests/test_registry.py"],
                         "the conflicted file is its task; the test file is what it changed beyond it")
        self.assertEqual(json.loads(resolution["ignored"]), ["resolve.log"])
        self.assertNotIn("resolve.log", self.main_files())

    def test_the_resolution_is_a_merge_commit_and_not_a_rework_round(self):
        s = self.store()
        resolution = self.changes(self.part)[-1]
        self.assertEqual(len(git(self.repo, "log", "-1", "--format=%P", resolution["sha"]).split()), 2)
        self.assertIn("conflicts resolved", git(self.repo, "log", "-1", "--format=%s", resolution["sha"]))
        part = s.task(self.part)
        self.assertEqual((part["status"], part["round"], part["conflict"], part["conflict_with"]),
                         ("merged", 0, None, None))

    def test_the_whole_was_reviewed_after_the_resolution(self):
        integ = self.store().integration("R-1")
        first = self.changes(integ["id"])[0]
        self.assertTrue(gitops.ok(self.repo, "merge-base", "--is-ancestor", self.changes(self.part)[-1]["sha"],
                                  first["sha"]), "the review of the whole starts from a branch with the resolution in")


class Fallback(Flow):
    """Stage 0's way out, which is the behaviour before it: a person is asked. From stage 1 the planner gets a note."""

    def test_markers_left_ask_the_person_and_answering_starts_another_resolver(self):
        self.start("two", FH_RESOLVE="markers")
        s = self.store()
        (conflict,) = self.conflicts()
        part = conflict["task"]
        d = s.open_decision("R-1")
        self.assertIsNotNone(d)
        self.assertEqual((d["raised_by"], d["task_id"]), ("scheduler", part), "raised by the system, on that part")
        self.assertIn("改了同一处", d["question"])
        self.assertIn("没有处理干净", d["question"])
        self.assertIn("registry.py", d["detail"])
        self.assertEqual(s.task(part)["status"], "escalated")
        self.assertEqual(self.changes(part)[1:], [], "nothing with markers in it was committed")
        os.environ["FH_RESOLVE"] = "resolve"
        self.ok("answer", d["id"], "0")
        self.run_to(3)
        self.assertEqual(self.sessions_of(part), ["implement", "resolve", "resolve"])
        self.assertEqual(self.store().requirement("R-1")["status"], AWAITING)
        self.assertIn('LANGS = ["en", "fr", "de"]', self.main_file("registry.py"))

    def test_a_resolver_that_gives_up_asks_the_person(self):
        self.start("two", FH_RESOLVE="giveup")
        (conflict,) = self.conflicts()
        d = self.store().open_decision("R-1")
        self.assertIsNotNone(d)
        self.assertEqual(d["task_id"], conflict["task"])
        self.assertIn("没法同时保留", d["question"])
        self.assertEqual(self.store().requirement("R-1")["status"], "approved")


class ReviewedPart(Flow):
    def test_a_part_with_its_own_review_is_reviewed_again_after_the_resolution(self):
        out = self.start("reviewed")
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, out)
        self.assertEqual(s.decisions("R-1"), [])
        (conflict,) = self.conflicts()
        part = conflict["task"]
        self.assertEqual(self.sessions_of(part), ["implement", "review", "resolve", "review"])
        self.assertIn('LANGS = ["en", "fr", "de"]', self.main_file("registry.py"))


# --- the store's rules ---------------------------------------------------------------------------

def bare(name: str, **more) -> dict:
    return {"name": name, "title": f"部分 {name}", "spec": f"Build {name}.", "checks": ["it exists.", "it works."],
            "depends_on": [], "review_first": False, **more}


class Rules(StoreCase):
    def planned(self, *parts) -> tuple[str, dict]:
        rid = self.submit()
        made = self.do("planner", "create_plan", requirement_id=rid, summary="说明", tasks=list(parts))
        return rid, made["parts"]

    def two_developed(self, **second) -> tuple[str, str, str]:
        """Two parts with nothing between them, both committed; the first is in the requirement branch."""
        rid, ids = self.planned(bare("a", files=["a.py"]), bare("b", files=["b.py"], **second))
        self.do("human", "approve_plan", requirement_id=rid)
        for name in ("a", "b"):
            self.do("system", "start_work", task_id=ids[name])
            self.do("implementer", "submit_change", task_id=ids[name], summary=f"built {name}")
            self.do("system", "record_change", task_id=ids[name], sha=f"sha-{name}", author="dsh",
                    changed=[f"{name}.py", "shared.py"])
        self.do("system", "merge", task_id=ids["a"])
        return rid, ids["a"], ids["b"]

    def test_a_plan_needs_no_files(self):
        rid, ids = self.planned(bare("a"), bare("b", files=[]))
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")
        self.assertEqual([json.loads(self.s.task(t)["files"]) for t in ids.values()], [[], []])

    def test_two_parts_may_name_the_same_place(self):
        _, ids = self.planned(bare("a", files=["api.py", "pkg/"]), bare("b", files=["api.py", "pkg/x.py", "API.py"]))
        self.assertEqual(json.loads(self.s.task(ids["b"])["files"]), ["api.py", "pkg/x.py", "API.py"])

    def test_a_malformed_hint_is_dropped_and_the_plan_stands(self):
        _, ids = self.planned(bare("a", files=["../out.py", "/etc/passwd", "", "ok.py", "ok.py", 7, "./pkg//"]))
        self.assertEqual(json.loads(self.s.task(ids["a"])["files"]), ["ok.py", "pkg/"])
        _, ids = self.planned(bare("b", files="b.py"))  # not a list at all
        self.assertEqual(json.loads(self.s.task(ids["b"])["files"]), [])

    def test_the_rest_of_a_plan_is_still_checked(self):
        rid = self.submit()
        with self.assertRaisesRegex(RuleError, "needs at least two acceptance checks"):
            self.do("planner", "create_plan", requirement_id=rid, summary="s", tasks=[bare("a", checks=["one"])])

    def test_a_defect_may_name_any_file_but_must_name_one(self):
        rid, tid = self.in_review()
        check = self.check_ids(tid)[0]
        for file in ("docs/guide.md", "../elsewhere.py", "pager_helpers.py"):
            made = self.do("reviewer", "report_defect", task_id=tid, check_id=check, file=file, summary="it is wrong")
            self.assertEqual(made["status"], "open")
        self.assertIn("name the file", self.refused("reviewer", "report_defect", task_id=tid, check_id=check,
                                                    file=" ", summary="it is wrong"))

    def test_a_change_lists_what_the_plan_did_not_name_for_its_task(self):
        _, a, b = self.two_developed()
        change = self.s.latest_change(b)
        self.assertEqual(json.loads(change["unplanned"]), ["shared.py"])
        self.assertEqual(json.loads(change["ignored"]), [])

    def test_a_conflict_sends_a_part_back_marked_with_the_other_side(self):
        _, a, b = self.two_developed()
        made = self.do("system", "record_conflict", task_id=b, files=["shared.py"], conflict_with=[a, b, "T-99", a])
        self.assertEqual(made, {"task_id": b, "status": "rework", "conflict": ["shared.py"], "conflict_with": [a]})
        part = self.s.task(b)
        self.assertEqual((part["status"], part["round"]), ("rework", 0), "a conflict is not a rework round")
        view = self.do("implementer", "get_task", task_id=b)
        mc = view["merge_conflict"]
        self.assertEqual(mc["files"], ["shared.py"])
        self.assertEqual(mc["this_part"], {"title": "部分 b", "spec": "Build b.", "commits": ["built b"]})
        self.assertEqual(mc["other_side"], [{"title": "部分 a", "spec": "Build a.", "commits": ["built a"]}])
        self.assertEqual(self.do("implementer", "get_task", task_id=a).get("merge_conflict"), None)

    def test_a_resolved_part_is_developed_again_and_the_mark_is_gone(self):
        _, a, b = self.two_developed()
        self.do("system", "record_conflict", task_id=b, files=["shared.py"], conflict_with=[a])
        self.do("implementer", "submit_change", task_id=b, summary="kept both")
        made = self.do("system", "record_change", task_id=b, sha="sha-merge", author="dsh",
                       changed=["shared.py", "tests/test_shared.py", "b.py"])
        self.assertEqual((made["status"], made["unplanned"]), ("developed", ["tests/test_shared.py"]))
        part = self.s.task(b)
        self.assertEqual((part["conflict"], part["conflict_with"], part["round"]), (None, None, 0))
        self.assertNotIn("merge_conflict", self.do("implementer", "get_task", task_id=b))
        self.do("system", "merge", task_id=b)

    def test_a_part_with_its_own_review_goes_back_to_review_after_the_resolution(self):
        _, a, b = self.two_developed(review_first=True)
        self.assertEqual(self.s.task(b)["status"], "in_review")
        self.do("reviewer", "finish_review", task_id=b, verdict="approve")
        self.do("system", "record_conflict", task_id=b, files=["shared.py"], conflict_with=[a])
        self.do("implementer", "submit_change", task_id=b, summary="kept both")
        made = self.do("system", "record_change", task_id=b, sha="sha-merge", author="dsh", changed=["shared.py"])
        self.assertEqual(made["status"], "in_review")

    def test_a_conflict_may_be_recorded_again_while_it_is_being_resolved(self):
        _, a, b = self.two_developed()
        self.do("system", "record_conflict", task_id=b, files=["shared.py"], conflict_with=[a])
        self.do("system", "record_conflict", task_id=b, files=["shared.py", "x.py"], conflict_with=[a])  # after an undo
        self.assertEqual(json.loads(self.s.task(b)["conflict"]), ["shared.py", "x.py"])

    def test_where_a_conflict_cannot_be_recorded(self):
        rid, ids = self.planned(bare("a"), bare("b"))
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=ids["a"])
        self.assertIn("in_progress", self.refused("system", "record_conflict", task_id=ids["a"], files=["x.py"]))
        _, a, b = self.two_developed()
        self.assertIn("name the conflicted files", self.refused("system", "record_conflict", task_id=b, files=[]))
        self.assertIn("integration task", self.refused("system", "record_conflict", task_id=b, files=["x.py"],
                                                       feedback=True))
        self.assertIn("role", self.refused("implementer", "record_conflict", task_id=b, files=["x.py"]))
        _, single = self.in_review()  # v0.1's single task has no branch to take anything into
        self.do("reviewer", "finish_review", task_id=single, verdict="approve")
        self.assertIn("only a part of a plan", self.refused("system", "record_conflict", task_id=single, files=["x.py"]))


class OldStore(unittest.TestCase):
    """A store made before this stage has neither column: it opens, and its old changes read as nothing unplanned."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fh-stage0-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def test_a_store_made_before_gets_its_columns_and_keeps_working(self):
        path = os.path.join(self.dir, "old.db")
        s = Store(path)
        rid = s.act("person", "human", "submit_requirement", text="做一个分页函数")["requirement_id"]
        tid = s.act("agy", "planner", "create_task", requirement_id=rid, title="t", spec="s", files=["pager.py"],
                    checks=["a", "b"])["task_id"]
        s.act("person", "human", "approve_plan", requirement_id=rid)
        s.act("scheduler", "system", "start_work", task_id=tid)
        s.act("dsh", "implementer", "submit_change", task_id=tid, summary="first")
        s.act("scheduler", "system", "record_change", task_id=tid, sha="abc", author="dsh", ignored=["notes.txt"])
        s.close()
        db = sqlite3.connect(path)
        db.execute("ALTER TABLE changes DROP COLUMN unplanned")
        db.execute("ALTER TABLE tasks DROP COLUMN conflict_with")
        db.commit()
        db.close()
        s = Store(path)
        self.addCleanup(s.close)
        self.assertEqual(s._missing_columns(), [])
        view = s.act("scheduler", "system", "get_task", task_id=tid)
        self.assertEqual(view["latest_change"]["ignored_paths"], ["notes.txt"])
        self.assertEqual(view["latest_change"]["unplanned_paths"], [])
        self.assertIsNone(s.task(tid)["conflict_with"])
        # and the old task goes on under the new rules: a defect outside its files is taken
        check = s.checks(tid)[0]["id"]
        made = s.act("codex", "reviewer", "report_defect", task_id=tid, check_id=check, file="notes.txt", summary="x")
        self.assertEqual(made["status"], "open")


# --- gitops on its own ---------------------------------------------------------------------------

class Git(unittest.TestCase):
    """A requirement branch R-1 with two parts' worktrees cut from it, as the scheduler makes them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-stage0-git-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "repo")
        gitops.init_repo(self.repo)
        self.write(self.repo, "app.py", "".join(f"line {i}\n" for i in range(1, 21)))
        self.write(self.repo, "data/kept.log", "tracked\n")
        self.write(self.repo, "data/big.json", "{}\n")
        gitops.git(self.repo, "add", "-A", "-f")
        gitops.git(self.repo, *gitops.NO_HOOKS, "commit", "-q", "-m", "start")
        self.req, self.p1, self.p2 = (os.path.join(self.tmp, n) for n in ("req", "p1", "p2"))
        gitops.ensure_task_tree(self.repo, self.req, "R-1", "main")
        gitops.ensure_task_tree(self.repo, self.p1, "T-1", "R-1")
        gitops.ensure_task_tree(self.repo, self.p2, "T-2", "R-1")

    def write(self, tree: str, path: str, body: str) -> None:
        full = os.path.join(tree, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(body)

    def edit(self, tree: str, n: int, text: str) -> None:
        with open(os.path.join(tree, "app.py"), encoding="utf-8") as f:
            lines = f.read().splitlines(keepends=True)
        lines[n - 1] = text + "\n"
        self.write(tree, "app.py", "".join(lines))

    def submit(self, tree: str, tid: str, n: int = 0) -> tuple[str, list[str]]:
        return gitops.commit_submission(tree, gitops.hygiene(tree), f"{tid} round {n}: work", f"{tid}.{n}.abcd",
                                        gitops.git(tree, "rev-parse", "HEAD"))

    def names(self, tree: str, sha: str) -> list[str]:
        return gitops.git(tree, "show", "--name-only", "--format=", sha).splitlines()

    def test_everything_changed_is_committed_but_new_caches_logs_and_big_files(self):
        self.edit(self.p1, 3, "changed")
        self.write(self.p1, "tests/test_registry.py", "a test nobody listed\n")
        self.write(self.p1, "pkg/.pytest_cache/v/lastfailed", "{}\n")
        self.write(self.p1, "pkg/__pycache__/mod.cpython-312.pyc", "junk")  # also in .gitignore: never listed
        self.write(self.p1, ".DS_Store", "junk")
        self.write(self.p1, "run.log", "debug\n")
        self.write(self.p1, "model.bin", "x" * (gitops.SMALL_FILE + 1))
        self.write(self.p1, "exactly.bin", "x" * gitops.SMALL_FILE)
        sha, left_out = self.submit(self.p1, "T-1")
        self.assertEqual(self.names(self.p1, sha), ["app.py", "exactly.bin", "tests/test_registry.py"])
        self.assertEqual(sorted(left_out), [".DS_Store", "model.bin", "pkg/.pytest_cache/v/lastfailed", "run.log"])
        self.assertTrue(os.path.exists(os.path.join(self.p1, "run.log")), "what is left out stays in the worktree")
        self.assertEqual(gitops.changed_in(self.p1, sha), ["app.py", "exactly.bin", "tests/test_registry.py"])

    def test_a_change_to_a_file_git_already_has_is_always_committed(self):
        self.write(self.p1, "data/kept.log", "tracked, and changed\n")
        self.write(self.p1, "data/big.json", "x" * (gitops.SMALL_FILE + 1))
        os.unlink(os.path.join(self.p1, "app.py"))
        sha, left_out = self.submit(self.p1, "T-1")
        self.assertEqual(left_out, [])
        self.assertEqual(self.names(self.p1, sha), ["app.py", "data/big.json", "data/kept.log"])
        # next round: the big file is tracked now, so a further change to it goes in too
        self.write(self.p1, "data/big.json", "y" * (gitops.SMALL_FILE + 2))
        sha, left_out = self.submit(self.p1, "T-1", 1)
        self.assertEqual((self.names(self.p1, sha), left_out), (["data/big.json"], []))

    def test_what_was_left_out_is_left_out_again_next_round_and_after_a_crash(self):
        self.edit(self.p1, 3, "changed")
        self.write(self.p1, "run.log", "debug\n")
        first = self.submit(self.p1, "T-1")
        self.assertEqual(self.submit(self.p1, "T-1"), first, "reused after a crash, with the same paths left out")
        self.edit(self.p1, 4, "changed again")
        sha, left_out = self.submit(self.p1, "T-1", 1)
        self.assertEqual((self.names(self.p1, sha), left_out), (["app.py"], ["run.log"]))

    def test_different_lines_merge_by_themselves(self):
        self.edit(self.p1, 3, "part 1 was here")
        self.submit(self.p1, "T-1")
        self.edit(self.p2, 17, "part 2 was here")
        self.submit(self.p2, "T-2")
        gitops.merge_into(self.req, "T-1", "Merge T-1")
        gitops.merge_into(self.req, "T-2", "Merge T-2")
        with open(os.path.join(self.req, "app.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("part 1 was here", text)
        self.assertIn("part 2 was here", text)

    def conflict(self) -> list[str]:
        self.edit(self.p1, 3, "part 1 was here")
        self.submit(self.p1, "T-1")
        self.edit(self.p2, 3, "part 2 was here")
        self.submit(self.p2, "T-2")
        gitops.merge_into(self.req, "T-1", "Merge T-1")
        with self.assertRaises(gitops.Conflict) as caught:
            gitops.merge_into(self.req, "T-2", "Merge T-2")
        self.assertEqual(caught.exception.paths, ["app.py"])
        self.assertFalse(gitops.merging(self.req), "the requirement's worktree is left clean")
        _, conflicted = gitops.merge_main_into(self.p2, "R-1", "Merge R-1 into T-2")
        return conflicted

    def test_the_same_line_conflicts_and_the_other_side_is_named(self):
        conflicted = self.conflict()
        self.assertEqual(conflicted, ["app.py"])
        self.assertEqual(gitops.conflict_markers(self.p2, conflicted), ["app.py"])
        self.assertEqual(gitops.others_in(self.p2, conflicted), ["T-1"])
        self.assertEqual(gitops.merge_main_into(self.p2, "R-1", "again")[1], ["app.py"], "found again, not restarted")

    def test_a_resolved_merge_keeps_what_the_resolver_changed_beyond_the_conflict(self):
        conflicted = self.conflict()
        self.write(self.p2, "app.py", gitops.git(self.req, "show", "R-1:app.py") + "\n")
        self.edit(self.p2, 3, "part 1 was here; part 2 was here")
        self.write(self.p2, "tests/test_app.py", "both parts' cases\n")  # not conflicted, not listed by anyone
        self.write(self.p2, "resolve.log", "what I tried\n")
        self.assertEqual(gitops.conflict_markers(self.p2, conflicted), [])
        sha, left_out = gitops.commit_merge(self.p2, gitops.hygiene(self.p2), "T-2 round 0: resolved", "T-2.0.beef")
        self.assertEqual(left_out, ["resolve.log"])
        self.assertEqual(len(gitops.git(self.p2, "log", "-1", "--format=%P", sha).split()), 2)
        self.assertEqual(gitops.git(self.p2, "show", f"{sha}:tests/test_app.py"), "both parts' cases")
        self.assertEqual(gitops.changed_in(self.p2, sha), ["app.py", "tests/test_app.py"],
                         "what the resolver changed, not everything the other side brought")
        gitops.merge_into(self.req, "T-2", "Merge T-2")
        self.assertIn("part 1 was here; part 2 was here", gitops.git(self.req, "show", "R-1:app.py"))

    def test_a_merge_that_fails_for_another_reason_is_not_a_conflict(self):
        self.write(self.p1, "new.py", "from the part\n")
        self.submit(self.p1, "T-1")
        self.write(self.req, "new.py", "in the way, untracked\n")
        with self.assertRaises(gitops.GitError) as caught:
            gitops.merge_into(self.req, "T-1", "Merge T-1")
        self.assertNotIsInstance(caught.exception, gitops.Conflict)


class Words(unittest.TestCase):
    def test_no_prompt_says_changes_outside_the_files_are_dropped(self):
        for name, text in prompts.BY_PURPOSE.items():
            with self.subTest(name):
                self.assertNotIn("are not committed", text.replace("files over 1 MB are not committed", ""))
                self.assertNotIn("only in the task's files", text)
                self.assertNotIn("exactly one part", text)
        self.assertIn("Everything you change is committed", prompts.IMPLEMENT)
        self.assertIn("a hint", prompts.IMPLEMENT)
        self.assertIn("other_side", prompts.RESOLVE)
        self.assertIn("merged_meanwhile", prompts.RESOLVE)

    def test_create_plan_does_not_require_files(self):
        part = tools.TOOLS["create_plan"]["inputSchema"]["properties"]["tasks"]["items"]
        self.assertNotIn("files", part["required"])
        self.assertNotIn("minItems", part["properties"]["files"])
        self.assertNotIn("only owned files are committed", json.dumps(tools.TOOLS))
        self.assertNotIn("a file the task owns", tools.TOOLS["report_defect"]["description"])


if __name__ == "__main__":
    unittest.main()
