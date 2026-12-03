"""v0.12, stages 1 and 2 (design 5.12): notes to the planner, and the planner's powers. With the fake harness and no
model.

Replays, each a whole requirement through the real scheduler:

    UnnamedFile       an implementer changes a file the plan did not name and leaves a note that asks for a ruling;
                      the planner lets it through; it is delivered, and the person was never asked
    UncoveredProblem  a reviewer finds a problem no check covers and leaves a note; the planner adds a check; the
                      reviewer reports the defect in the next review; it is fixed
    FailedTwice       a defect fails verification twice: the planner, not the person, decides (one more try)
    NeedsThePerson    an implementer needs the person: the question comes from the planner, and the answer returns
                      to the planner, whose ruling tells the implementer
    ResolverGivesUp   a resolve session gives up; the planner rules; a second resolve session finishes
    MarkersLeft       a resolve session leaves conflict markers: the system's note, the planner rules, another resolves
    RefusedTwice      a planner refuses a note twice on one task: the third refusal is refused by the store, and the
                      round count has not moved
    PersonsCheck      a check from the person's own words: the planner cannot drop or change it, nor replace it by
                      quoting what they said before it; it replaces it by quoting what they said later

The store's rules, with no harness:

    Notes             who leaves a note and when; what stops a task and what does not; where a ruling sends it
    Guards            what keeps an implementer and a planner from going round for ever
    Powers            revise_spec, set_check, amend_plan; what comes from the person's words; the report tells of it
    OldStores         a store made before these stages

Run:  python3 -m unittest tests.test_v012_notes -v
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands import prompts, tools  # noqa: E402
from freehands.store import ABORT_OPTION, AWAITING, MAX_NOTED, MAX_REFUSALS, RuleError, Store  # noqa: E402
from tests.test_rules import CHECKS, StoreCase, settle  # noqa: E402
from tests.test_v012_stage0 import GREETING, PLANS, Flow as Stage0Flow, bare, evidence, union  # noqa: E402

M = "fake:tests.test_v012_notes:"
BEYOND = "tests/test_registry.py lists every language, so adding one breaks it: I changed it too."
ASKED = "The plan does not say whether the French greeting is formal or informal. Only the person knows."


def case() -> str:
    return os.environ.get("FH_CASE", "")


# --- scripted agents -----------------------------------------------------------------------------

def planner(agent) -> str:
    if agent.purpose == "plan":
        view = agent.call("get_requirement")
        parts = list(PLANS[os.environ.get("FH_PLAN", "one")])
        # What the person said in the conversation before the plan (design 5.13) becomes a check that quotes them.
        said = [t["text"] for t in view["conversation"]["turns"] if t["who"] == "person" and t["kind"] == "say"]
        if said:
            parts[0] = {**parts[0], "checks_from_person": [{"text": text, "quote": text} for text in said]}
        made = agent.call("create_plan", summary="做完之后多出法语和德语两种问候。", tasks=parts)
        return str(len(made["parts"]))
    if agent.purpose == "ruling":
        return ruling(agent)
    req = agent.call("get_requirement")  # the report: it tells the person what the planner changed in the plan
    agent.call("get_task")
    told = [c for c in req.get("plan_changes", []) if not c["in_a_report"]]
    agent.call("write_report", text="交付了问候语。", plan_changes="\n".join(f"我改了计划：{c['reason']}" for c in told))
    return "reported"


def ruling(agent) -> str:
    """The planner rules on every note that waits on its task. What it does depends on what the note is."""
    req = agent.call("get_requirement")
    view = agent.call("get_task")
    tid = view["task"]["id"]
    evidence(agent, {"task": tid, "notes": view["notes"], "rulings": view.get("rulings"),
                     "unplanned": (view["latest_change"] or {}).get("unplanned_paths"),
                     "merge_conflict": view.get("merge_conflict")})
    for n in [n for n in view["notes"] if n["status"] == "open"]:
        answer = n.get("person_asked") if (n.get("person_asked") or {}).get("answered") else None
        if case() == "replace":
            theirs = next(c for p in req["plans"] for c in p["checks"] if c["from_person"] and c["status"] == "active")
            if not answer:
                # Three ways round the person's own check, each of which the store must refuse; then the right one.
                why = "the implementer says the users are teenagers"
                agent.try_call("set_check", op="drop", check_id=theirs["id"], reason=why)
                agent.try_call("set_check", op="change", check_id=theirs["id"], text="法语的问候用 salut。", reason=why)
                agent.try_call("set_check", op="replace", check_id=theirs["id"], text="法语的问候用 salut。", reason=why,
                               quote=req["requirement"]["text"][:8])  # words they said BEFORE the check
                agent.call("escalate", question="你要求法语问候用 bonjour。写代码的一方觉得用户是年轻人，想改成 salut，可以吗？",
                           options=["改成 salut", "保持 bonjour"])
                return "asked"
            agent.call("set_check", op="replace", check_id=theirs["id"], text="法语的问候用 salut。",
                       reason="the person changed their mind", quote="改成 salut")
            agent.call("rule_note", note_id=n["id"], verdict="let_through", reason="The person agreed: use salut.")
        elif n["kind"] == "person":
            if not answer:
                agent.call("escalate", question="法语的问候要正式的还是随意的？", options=["正式的", "随意的"])
                return "asked"
            agent.call("rule_note", note_id=n["id"], verdict="let_through",
                       reason=f"The person chose: {answer['choice']}. Write the greeting that way.")
        elif n["from"] == "reviewer":
            agent.call("set_check", op="add", part=tid, text="README.md 里写明支持法语。",
                       reason="验收时发现说明文档没提法语")
            agent.call("rule_note", note_id=n["id"], verdict="let_through", reason="a check covers it now")
        elif n.get("topic") == "failed_fix":
            agent.call("rule_note", note_id=n["id"], verdict="refuse", reason="One more try: fix it properly this time.")
        elif case() == "giveup" or n.get("topic") == "conflict":
            agent.call("rule_note", note_id=n["id"], verdict="refuse",
                       reason="Keep every language of both sides, in the order en, fr, de.")
        elif case() == "refuse":
            tried = agent.try_call("rule_note", note_id=n["id"], verdict="refuse", reason="Do not touch the test file.")
            if isinstance(tried, str):  # the store's guard: two refusals on this task already
                evidence(agent, {"task": tid, "guard": tried})
                agent.call("rule_note", note_id=n["id"], verdict="let_through", reason="Let it stand.")
        else:
            agent.call("rule_note", note_id=n["id"], verdict="let_through", reason="It serves what the person asked for.")
    return "ruled"


def resolve(agent, view) -> str:
    """FH_RESOLVE: giveup (leaves the planner a note, once) | markers (says it is done with the markers in, once) |
    resolve. After the planner refused a note, it does as the planner's reason says."""
    told = [n for n in view.get("notes", []) if n.get("verdict") == "refuse"]
    evidence(agent, {"task": view["task"]["id"], "told": [n["reason"] for n in told]})
    mode = os.environ.get("FH_RESOLVE", "resolve")
    if mode == "giveup" and not told:
        agent.call("leave_note", kind="ruling", text="Both parts set LANGS on the same line and I cannot tell which "
                                                     "order the person wants; the two sides cannot both be kept as is.")
        return "gave up"
    if mode == "markers" and not told:
        agent.call("submit_change", summary="resolved")  # it is not: the markers are still in the file
        return "claimed"
    text = agent.read("registry.py")
    hunk = re.search(r"<<<<<<< .*?\n(.*?)=======\n(.*?)>>>>>>> .*?\n", text, re.S)
    listed = "[" + ", ".join(f'"{x}"' for x in union(hunk.group(1), hunk.group(2))) + "]"
    agent.write("registry.py", text[:hunk.start()] + f"LANGS = {listed}\n" + text[hunk.end():])
    agent.call("submit_change", summary="kept both sides' languages" + (", as the planner ruled" if told else ""))
    return "resolved"


def implementer(agent) -> str:
    view = agent.call("get_task")
    task, notes = view["task"], view.get("notes", [])
    if agent.purpose == "resolve":
        return resolve(agent, view)
    if "parts" in view:  # the integration task: fix each defect in the file it names
        again = any(n.get("verdict") == "refuse" for n in notes)  # the planner said how: do it properly
        for d in view["defects"]:
            if d["status"] == "open":
                old = agent.read(d["file"]) if os.path.exists(os.path.join(agent.cwd, d["file"])) else ""
                agent.write(d["file"], old + f"# fixed {d['id']} {'properly' if again else 'somehow'}\n")
                agent.call("mark_fixed", defect_id=d["id"], note="fixed")
        agent.call("submit_change", summary="fixed what the review of the whole found")
        return "fixed"
    lang = "fr" if "法语" in task["title"] else "de"
    greeting = GREETING[lang]
    if case() in ("person", "replace"):
        if not notes:  # nothing it can decide: it leaves the note and ends, with nothing submitted
            agent.call("leave_note", kind="person", text=ASKED)
            return "left a note"
        ruled = next(n["reason"] for n in notes if n.get("verdict"))  # the planner's ruling is its instruction
        greeting = "salut" if "随意" in ruled or "salut" in ruled else "bonjour"
    agent.write(f"{lang}.py", f"GREETING = {greeting!r}\n")
    agent.write("registry.py", agent.read("registry.py").replace('LANGS = ["en"]', f'LANGS = ["en", "{lang}"]'))
    if case() in ("unnamed", "refuse"):
        agent.write("tests/test_registry.py", agent.read("tests/test_registry.py").replace(
            'EXPECTED = ["en"]', f'EXPECTED = ["en", "{lang}"]'))
        agent.call("leave_note", kind="ruling", text=BEYOND)
    if case() == "info":
        agent.call("leave_note", kind="info", text="I kept the greeting lower-case, like the English one.")
    agent.call("submit_change", summary=f"added {lang}: its module and its entry in LANGS")
    return "submitted"


def reviewer(agent) -> str:
    if agent.purpose == "align":  # the plan check before work starts (design 5.10): nothing to raise
        agent.call("finish_alignment")
        return "nothing to raise"
    view = agent.call("get_task")
    whole = "parts" in view
    for d in view["defects"]:
        if d["status"] == "fixed":
            body = agent.read(d["file"]) if os.path.exists(os.path.join(agent.cwd, d["file"])) else ""
            want = f"# fixed {d['id']} properly" if case() == "failed" else f"# fixed {d['id']}"
            if "noted" in agent.call("verify_fix", defect_id=d["id"], passed=want in body, note="looked for the fix"):
                return "the planner decides on it now"
    if case() == "failed" and whole and not view["defects"] and view["task"]["round"] == 0:
        agent.call("report_defect", check_id=view["acceptance_checks"][0]["id"], file="registry.py",
                   summary="registry.py does not say who added which language")
    if case() == "uncovered" and whole:
        covered = next((c for c in view["acceptance_checks"] if "README" in c["text"]), None)
        if covered is None and not view.get("notes"):
            # A real problem no check covers: not a defect yet. The planner hears of it; the review goes on.
            agent.call("leave_note", kind="ruling", text="README.md does not say that French is available, and no "
                                                         "acceptance check covers the documentation.")
        elif covered and not view["defects"] and not os.path.exists(os.path.join(agent.cwd, "README.md")):
            agent.call("report_defect", check_id=covered["id"], file="README.md",
                       summary="README.md does not say that French is available")
    open_now = [d for d in agent.call("get_task")["defects"] if d["status"] == "open"]
    agent.call("finish_review", verdict="request_changes" if open_now else "approve")
    return "sent back" if open_now else "approved"


# --- the replays ----------------------------------------------------------------------------------

class Flow(Stage0Flow):
    AGENTS = M

    def notes(self, tid: str | None = None) -> list[dict]:
        return self.store().memos("R-1", tid)

    def refused(self) -> list[tuple[str, str]]:
        return [(e["action"], json.loads(e["detail"])["refused"]) for e in self.store().events() if not e["ok"]]

    def results(self, action: str) -> list[dict]:
        return [json.loads(e["detail"])["result"] for e in self.events(action, ok=True)]

    def integ(self) -> str:
        return self.store().integration("R-1")["id"]


class UnnamedFile(Flow):
    SHARED = True

    def build(self):
        self.out = self.start("one", FH_CASE="unnamed")

    def test_it_is_delivered_and_the_person_was_never_asked(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(s.decisions("R-1"), [])
        self.assertEqual(self.refused(), [])

    def test_the_change_carries_the_note_and_stops_before_anyone_builds_on_it(self):
        (note,) = self.notes("T-1")
        (change,) = self.changes("T-1")
        self.assertEqual((note["author"], note["kind"], note["text"], note["change_id"]),
                         ("implementer", "ruling", BEYOND, change["id"]))
        self.assertIn("tests/test_registry.py", json.loads(change["unplanned"]))
        (recorded,) = [r for r in self.results("record_change") if r["change_id"] == change["id"]]
        self.assertEqual((recorded["status"], recorded["goes_on_to"]), ("noted", "developed"))
        self.assertIn("the planner rules on its notes before it goes on", self.out)

    def test_the_planner_was_brought_in_and_saw_the_note_and_what_the_plan_did_not_name(self):
        self.assertEqual(self.sessions_of("T-1"), ["implement", "ruling"])
        (saw,) = self.seen("ruling")
        self.assertEqual([(n["from"], n["kind"], n["text"], n["status"]) for n in saw["notes"]],
                         [("implementer", "ruling", BEYOND, "open")])
        self.assertIn("tests/test_registry.py", saw["unplanned"])
        self.assertEqual(saw["rulings"]["goes_on_to"], "developed")

    def test_the_planner_still_sees_it_when_it_writes_the_report_and_the_summary_counts_the_note(self):
        from freehands.scheduler import report
        s = self.store()
        (part,) = [p for p in s.act("agy", "planner", "get_requirement", requirement_id="R-1")["plans"]
                   if p["task_id"] == "T-1"]
        self.assertIn("tests/test_registry.py", part["changed_beyond_the_plan"])
        self.assertNotIn("changed_beyond_the_plan",
                         s.act("codex", "reviewer", "get_requirement", requirement_id="R-1")["plans"][0])
        self.assertIn("  notes for the planner: 1 (0 from the system) | let through 1, refused 0 | changes to the plan: 0",
                      report(s, "R-1"))

    def test_the_planner_let_it_through_and_the_file_is_in_the_delivery(self):
        (note,) = self.notes("T-1")
        self.assertEqual((note["status"], note["verdict"]), ("ruled", "let_through"))
        self.assertIn('EXPECTED = ["en", "fr"]', self.main_file("tests/test_registry.py"))

    def test_it_cost_one_planner_session_and_no_rework_round(self):
        purposes = [p for p in self.purposes() if p != "align"]
        self.assertEqual(purposes, ["converse", "scan", "plan", "implement", "ruling", "review", "report"])
        self.assertEqual(self.store().task("T-1")["round"], 0)


class InfoOnly(Flow):
    def test_a_note_that_only_informs_stops_nothing_and_the_planner_reads_it_later(self):
        out = self.start("one", FH_CASE="info")
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, out)
        self.assertNotIn("ruling", self.purposes())
        (note,) = self.notes("T-1")
        self.assertEqual((note["kind"], note["verdict"]), ("info", None))
        seen = s.act("scheduler", "system", "get_requirement", requirement_id="R-1")["notes"]
        self.assertEqual([(n["part"], n["kind"], n["status"]) for n in seen], [("T-1", "info", "told")])


class UncoveredProblem(Flow):
    SHARED = True

    def build(self):
        self.out = self.start("one", FH_CASE="uncovered")

    def test_it_is_delivered_and_the_person_was_never_asked(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(s.decisions("R-1"), [])
        self.assertEqual(self.refused(), [], "D7: before, the reviewer could only ask the person")

    def test_the_reviewer_left_a_note_and_finished_its_review(self):
        (note,) = self.notes(self.integ())
        self.assertEqual((note["author"], note["kind"], note["verdict"]), ("reviewer", "ruling", "let_through"))
        first = self.results("finish_review")[0]
        self.assertEqual((first["status"], first["goes_on_to"]), ("noted", "accepted"))

    def test_the_planner_added_a_check_and_the_whole_was_reviewed_again(self):
        s = self.store()
        (added,) = [c for c in s.checks(self.integ()) if "README" in c["text"]]
        self.assertEqual((added["source"], added["from_person"]), ("planner", 0))
        (change,) = s.plan_changes("R-1")
        self.assertEqual((change["kind"], json.loads(change["what"])["op"]), ("check", "add"))
        self.assertEqual(self.sessions_of(self.integ()), ["review", "ruling", "review", "implement", "review", "report"])

    def test_the_reviewer_reported_the_defect_against_the_new_check_and_it_was_fixed(self):
        s = self.store()
        (defect,) = s.defects(self.integ())
        (added,) = [c for c in s.checks(self.integ()) if "README" in c["text"]]
        self.assertEqual((defect["check_id"], defect["file"], defect["status"], defect["closed_by"]),
                         (added["id"], "README.md", "closed", "reviewer"))
        self.assertIn(f"# fixed {defect['id']}", self.main_file("README.md"))

    def test_the_report_tells_the_person_what_the_planner_changed_in_the_plan(self):
        self.assertIn("我改了计划：验收时发现说明文档没提法语", self.store().requirement("R-1")["report"])


class FailedTwice(Flow):
    SHARED = True

    def build(self):
        self.out = self.start("one", FH_CASE="failed")

    def test_the_planner_decided_and_the_person_was_never_asked(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(s.decisions("R-1"), [], "D10: before, the system asked the person at once")
        (note,) = self.notes(self.integ())
        self.assertEqual((note["author"], note["topic"], note["verdict"]), ("system", "failed_fix", "refuse"))

    def test_the_sessions_went_review_fix_review_fix_review_ruling_fix_review(self):
        self.assertEqual(self.sessions_of(self.integ()), ["review", "implement", "review", "implement", "review",
                                                          "ruling", "implement", "review", "report"])

    def test_the_one_more_try_followed_the_planners_reason_and_passed(self):
        (defect,) = self.store().defects(self.integ())
        self.assertEqual((defect["status"], defect["closed_by"]), ("closed", "reviewer"))
        self.assertEqual(defect["ruling_note"], "One more try: fix it properly this time.")
        self.assertIn(f"# fixed {defect['id']} properly", self.main_file("registry.py"))

    def test_another_try_at_a_fix_is_a_rework_round(self):
        self.assertEqual(self.store().task(self.integ())["round"], 3)


class NeedsThePerson(Flow):
    SHARED = True

    def build(self):
        self.first = self.start("one", FH_CASE="person")
        s = self.store()
        self.question = s.open_decision("R-1")
        self.waiting = dict(s.task("T-1"))
        self.before = self.sessions_of("T-1")
        self.ok("answer", self.question["id"], "1", "--note", "随意一点，像朋友之间")
        self.out = self.run_to(3)

    def test_the_question_comes_from_the_planner_not_from_the_implementer(self):
        q = self.question
        self.assertIsNotNone(q, self.first)
        self.assertEqual((q["role"], q["task_id"], q["question"]), ("planner", "T-1", "法语的问候要正式的还是随意的？"))
        self.assertEqual(q["options"], ["正式的", "随意的", ABORT_OPTION])
        self.assertEqual(json.loads(q["effects"]), ["resume", "resume", "abort"], "the options are words, not effects")
        self.assertEqual(self.before, ["implement", "ruling"])
        self.assertEqual([e["role"] for e in self.events("escalate")], ["planner"])
        self.assertIn("the choices are words for the planner", self.first)

    def test_the_task_waits_for_the_ruling_while_the_person_is_asked(self):
        self.assertEqual((self.waiting["status"], self.waiting["resume_status"]), ("noted", "in_progress"))
        (note,) = self.notes("T-1")
        self.assertEqual((note["kind"], note["text"], note["decision_id"]), ("person", ASKED, self.question["id"]))

    def test_the_answer_returns_to_the_planner_who_rules(self):
        self.assertEqual(self.sessions_of("T-1"), ["implement", "ruling", "ruling", "implement"])
        asked = self.seen("ruling")[1]["notes"][0]["person_asked"]
        self.assertEqual(asked, {"question": "法语的问候要正式的还是随意的？", "answered": True, "choice": "随意的",
                                 "note": "随意一点，像朋友之间"})
        (note,) = self.notes("T-1")
        self.assertEqual((note["verdict"], note["reason"]),
                         ("let_through", "The person chose: 随意的. Write the greeting that way."))

    def test_the_planners_ruling_reaches_the_implementer_and_the_work_is_delivered(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(self.main_file("fr.py"), "GREETING = 'salut'")
        self.assertEqual(len(s.decisions("R-1")), 1)
        self.assertEqual(self.refused(), [])


class ResolverGivesUp(Flow):
    SHARED = True

    def build(self):
        self.out = self.start("two", FH_CASE="giveup", FH_RESOLVE="giveup")
        (self.conflict,) = self.conflicts()
        self.part = self.conflict["task"]

    def test_it_reaches_acceptance_and_the_person_was_never_asked(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(s.decisions("R-1"), [], "stage 0 asked the person here")
        self.assertEqual(self.refused(), [])

    def test_the_resolver_left_a_note_and_the_part_stopped_for_the_planner(self):
        (note,) = self.notes(self.part)
        self.assertEqual((note["author"], note["kind"], note["change_id"]), ("implementer", "ruling", None))
        (held,) = self.results("hold_for_notes")
        self.assertEqual((held["task_id"], held["goes_on_to"]), (self.part, "rework"))
        self.assertIn("a note waits for the planner's ruling", self.out)

    def test_the_planner_ruled_seeing_both_sides_and_a_second_resolver_finished(self):
        self.assertEqual(self.sessions_of(self.part), ["implement", "resolve", "ruling", "resolve"])
        (saw,) = self.seen("ruling")
        self.assertEqual(saw["merge_conflict"]["files"], ["registry.py"])
        self.assertEqual(len(saw["merge_conflict"]["other_side"]), 1)
        (note,) = self.notes(self.part)
        self.assertEqual((note["verdict"], note["reason"]),
                         ("refuse", "Keep every language of both sides, in the order en, fr, de."))
        first, second = self.seen("resolve")
        self.assertEqual((first["told"], second["told"]), ([], [note["reason"]]))

    def test_both_sides_are_in_main_and_neither_the_resolution_nor_the_refusal_was_a_round(self):
        self.assertIn('LANGS = ["en", "fr", "de"]', self.main_file("registry.py"))
        part = self.store().task(self.part)
        self.assertEqual((part["status"], part["round"], part["conflict"]), ("merged", 0, None))


class MarkersLeft(Flow):
    def test_markers_left_go_to_the_planner_and_another_resolver_finishes(self):
        out = self.start("two", FH_RESOLVE="markers")
        s = self.store()
        (conflict,) = self.conflicts()
        part = conflict["task"]
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, out)
        self.assertEqual(s.decisions("R-1"), [], "stage 0 asked the person here")
        (note,) = self.notes(part)
        self.assertEqual((note["author"], note["topic"], note["verdict"]), ("system", "conflict", "refuse"))
        self.assertIn("registry.py", note["text"])
        self.assertIn("nothing committed, and the planner rules", out)
        self.assertEqual(self.sessions_of(part), ["implement", "resolve", "ruling", "resolve"])
        self.assertEqual(len(self.changes(part)), 2, "nothing with markers in it was committed")
        self.assertIn('LANGS = ["en", "fr", "de"]', self.main_file("registry.py"))


class RefusedTwice(Flow):
    SHARED = True

    def build(self):
        self.out = self.start("one", FH_CASE="refuse")

    def test_two_refusals_then_the_store_refuses_the_third(self):
        self.assertEqual([n["verdict"] for n in self.notes("T-1")], ["refuse", "refuse", "let_through"])
        ((action, why),) = self.refused()
        self.assertEqual(action, "rule_note")
        self.assertIn(f"you refused {MAX_REFUSALS} notes on this task already", why)
        self.assertIn("ask the person with escalate", why)

    def test_the_planner_was_told_how_many_refusals_it_had_left(self):
        self.assertEqual([r["rulings"]["refusals_left"] for r in self.seen("ruling") if "rulings" in r], [2, 1, 0])

    def test_the_round_count_has_not_moved(self):
        # Decision 6 (2026-12-03): a rework that follows a refused note is not a round of the fix loop.
        s = self.store()
        self.assertEqual((s.task("T-1")["round"], s.task("T-1")["round_limit"]), (0, 4))
        self.assertEqual([c["round"] for c in self.changes("T-1")], [0, 0, 0])
        self.assertEqual(self.sessions_of("T-1"), ["implement", "ruling"] * 3)

    def test_it_is_delivered_and_the_person_was_never_asked(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(s.decisions("R-1"), [])


class PersonsCheck(Flow):
    SHARED = True
    THEIRS = "法语的问候用 bonjour。"

    def build(self):
        os.environ.update(FH_PLAN="one", FH_CASE="replace")
        self.ok("submit", "让问候支持法语和德语。")
        self.ok("say", "R-1", self.THEIRS)  # said in the conversation, before the plan (design 5.13)
        self.run_to(3)
        self.ok("approve", "R-1")
        self.first = self.run_to(3)
        self.question = self.store().open_decision("R-1")
        self.ok("answer", self.question["id"], "0", "--note", "好，改成 salut 吧")
        self.out = self.run_to(3)

    def test_no_agent_drops_changes_or_replaces_it_by_earlier_words(self):
        refused = self.refused()
        self.assertEqual([a for a, _ in refused], ["set_check"] * 3, refused)
        for _, why in refused:
            self.assertIn("comes from the person's own words", why)
        self.assertIn("no agent can drop it", refused[0][1])
        self.assertIn("no agent can change it", refused[1][1])
        self.assertIn("Only the person's later words can", refused[2][1])
        self.assertIsNotNone(self.question, self.first)

    def test_quoting_their_later_words_replaces_it_and_the_old_check_is_kept(self):
        s = self.store()
        checks = {c["text"]: c for c in s.checks("T-1", active_only=False)}
        old, new = checks[self.THEIRS], checks["法语的问候用 salut。"]
        self.assertEqual((old["from_person"], old["quote"], old["status"], old["replaced_by"], old["void_quote"]),
                         (1, self.THEIRS, "replaced", new["id"], "改成 salut"))
        self.assertEqual((new["status"], new["from_person"], new["quote"]), ("active", 1, "改成 salut"))
        self.assertNotIn(self.THEIRS, [c["text"] for c in s.checks("T-1")])

    def test_it_is_delivered_as_they_said_later_and_the_report_tells_them(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertEqual(self.main_file("fr.py"), "GREETING = 'salut'")
        self.assertIn("我改了计划：the person changed their mind", s.requirement("R-1")["report"])


# --- the store's rules ----------------------------------------------------------------------------

class Notes(StoreCase):
    def working(self) -> tuple[str, str]:
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        return rid, tid

    def test_a_note_has_a_kind_some_text_and_a_length(self):
        rid, tid = self.working()
        self.assertIn("one of info, ruling, person", self.refused("implementer", "leave_note", task_id=tid,
                                                                  kind="question", text="x"))
        self.assertIn("write the note", self.refused("implementer", "leave_note", task_id=tid, kind="info", text=" "))
        self.assertIn("at most 1500", self.refused("implementer", "leave_note", task_id=tid, kind="info",
                                                   text="x" * 1501))
        self.assertEqual(self.s.memos(rid), [])

    def test_each_role_leaves_notes_only_while_it_works_on_the_task(self):
        rid, tid = self.working()
        self.assertIn("`in_progress`", self.refused("reviewer", "leave_note", task_id=tid, kind="info", text="x"))
        self.submit_and_record(tid)
        self.assertIn("`in_review`", self.refused("implementer", "leave_note", task_id=tid, kind="info", text="x"))
        self.note(tid, "reviewer", kind="info", text="looked at it")
        for role in ("planner", "human", "system"):
            self.assertEqual(self.refused(role, "leave_note", task_id=tid, kind="info", text="x"),
                             f"role `{role}` may not leave_note")

    def test_a_note_that_only_informs_stops_nothing(self):
        rid, tid = self.working()
        made = self.do("implementer", "leave_note", task_id=tid, kind="info", text="I renamed a helper")
        self.assertIn("Go on with your work", made["note"])
        self.do("implementer", "submit_change", task_id=tid, summary="done")
        recorded = self.do("system", "record_change", task_id=tid, sha="a1", author="dsh")
        self.assertEqual(recorded["status"], "in_review")
        (note,) = self.s.memos(rid)
        self.assertEqual((note["change_id"], note["status"]), (recorded["change_id"], "open"))
        self.assertEqual(self.s.blocking_notes(tid), [])
        self.assertIn("does not wait for a ruling", self.refused("planner", "rule_note", task_id=tid, note_id=note["id"],
                                                                 verdict="let_through", reason="r"))

    def test_do_first_a_note_that_asks_for_a_ruling_stops_the_change_before_review(self):
        rid, tid = self.working()
        made = self.do("implementer", "leave_note", task_id=tid, kind="ruling", text="the spec and C-2 disagree")
        self.assertIn("Do first", made["note"])
        self.assertEqual(self.s.task(tid)["status"], "in_progress", "the implementer goes on")
        self.do("implementer", "submit_change", task_id=tid, summary="done, by my best judgement")
        recorded = self.do("system", "record_change", task_id=tid, sha="a1", author="dsh")
        self.assertEqual((recorded["status"], recorded["goes_on_to"]), ("noted", "in_review"))
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "in_review"))
        self.assertEqual(self.s.memos(rid)[0]["change_id"], recorded["change_id"])
        self.assertIn("`noted`", self.refused("reviewer", "finish_review", task_id=tid, verdict="approve"))

    def test_let_through_sends_it_where_it_was_going(self):
        rid, tid = self.working()
        self.note(tid, "implementer")
        self.submit_and_record(tid)
        result = self.rule(tid, verdict="let_through")
        self.assertEqual((result["task_status"], result["left"]), ("in_review", []))
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"], task["round"]), ("in_review", None, 0))

    def test_decision_6_a_refusal_sends_it_back_and_is_not_a_round(self):
        rid, tid = self.working()
        self.note(tid, "implementer")
        self.submit_and_record(tid)
        result = self.rule(tid, verdict="refuse", reason="put the old name back")
        self.assertEqual(result["task_status"], "rework")
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["round"], task["round_limit"], task["redo"]), ("rework", 0, 4, 1))
        token = self.session(rid, "implementer", "implement", tid)
        (seen,) = self.s.act_session(token, "get_task")["notes"]
        self.assertEqual((seen["status"], seen["verdict"], seen["reason"]), ("ruled", "refuse", "put the old name back"))
        self.assertNotIn("must_ask_the_person_first", seen)
        self.submit_and_record(tid, "a2")
        self.assertEqual((self.s.task(tid)["status"], self.s.task(tid)["redo"]), ("in_review", 0))

    def test_every_note_of_the_task_is_ruled_before_it_goes_on_and_one_refusal_sends_it_back(self):
        rid, tid = self.working()
        first, second = self.note(tid, "implementer", text="one"), self.note(tid, "implementer", kind="person", text="two")
        self.submit_and_record(tid)
        result = self.do("planner", "rule_note", task_id=tid, note_id=first, verdict="let_through", reason="fine")
        self.assertEqual(result["left"], [second])
        self.assertNotIn("task_status", result)
        self.assertEqual(self.s.task(tid)["status"], "noted")
        result = self.do("planner", "rule_note", task_id=tid, note_id=second, verdict="refuse", reason="no")
        self.assertEqual(result["task_status"], "rework")

    def test_a_note_and_no_submission_stops_the_task_where_it_is_once_the_session_is_over(self):
        rid, tid = self.working()
        self.assertIn("no note", self.refused("system", "hold_for_notes", task_id=tid))
        self.note(tid, "implementer", kind="person", text="only the person can say")
        held = self.hold(tid)
        self.assertEqual((held["status"], held["goes_on_to"]), ("noted", "in_progress"))
        self.assertEqual(self.rule(tid, verdict="let_through", reason="go on as you proposed")["task_status"],
                         "in_progress")

    def test_a_submission_is_committed_before_the_task_is_held(self):
        rid, tid = self.working()
        self.note(tid, "implementer")
        self.do("implementer", "submit_change", task_id=tid, summary="done")
        self.assertIn("a submission to commit first", self.refused("system", "hold_for_notes", task_id=tid))

    def test_a_reviewers_note_lets_it_finish_the_review_then_the_planner_rules(self):
        rid, tid = self.in_review()
        made = self.do("reviewer", "leave_note", task_id=tid, kind="ruling", text="no check covers an empty list")
        self.assertIn("call finish_review", made["note"])
        result = self.do("reviewer", "finish_review", task_id=tid, verdict="approve")
        self.assertEqual((result["status"], result["goes_on_to"]), ("noted", "accepted"))
        self.assertIn("`noted`", self.refused("system", "merge", task_id=tid))
        self.assertEqual(self.rule(tid, verdict="let_through")["task_status"], "accepted")

    def test_refusing_a_reviewers_note_sends_nothing_back_and_is_not_counted(self):
        rid, tid = self.in_review()
        for _ in range(MAX_REFUSALS + 1):
            self.note(tid, "reviewer", text="no check covers an empty list")
            self.do("reviewer", "finish_review", task_id=tid, verdict="approve")
            self.assertEqual(self.rule(tid, verdict="refuse", reason="not asked for")["task_status"], "accepted")
            self.s.db.execute("UPDATE tasks SET status = 'in_review' WHERE id = ?", (tid,))  # as if reviewed again

    def test_d7_the_planner_adds_a_check_and_the_task_is_reviewed_against_it(self):
        rid, tid = self.in_review()
        self.note(tid, "reviewer", text="no check covers an empty list")
        self.do("reviewer", "finish_review", task_id=tid, verdict="approve")
        added = self.do("planner", "set_check", requirement_id=rid, op="add", part=tid, text="空列表返回空列表。",
                        reason="the reviewer is right")["check_id"]
        self.assertEqual(self.rule(tid, verdict="let_through")["task_status"], "in_review")
        self.report(tid, check=added, summary="paginate([], 1, 1) raises")

    def test_the_scheduler_leaves_a_note_of_its_own_and_the_submission_is_void(self):
        rid, tid = self.working()
        self.do("implementer", "submit_change", task_id=tid, summary="done")
        made = self.do("system", "system_note", task_id=tid, text="conflict markers are left in a.py", topic="conflict")
        task = self.s.task(tid)
        self.assertEqual((made["status"], task["status"], task["resume_status"], task["pending_submission"]),
                         ("noted", "noted", "in_progress", None))
        (note,) = self.s.blocking_notes(tid)
        self.assertEqual((note["author"], note["kind"], note["topic"]), ("system", "ruling", "conflict"))
        self.assertEqual(self.refused("implementer", "system_note", task_id=tid, text="x"),
                         "role `implementer` may not system_note")

    def test_everyone_on_the_task_reads_the_notes_and_the_planner_reads_them_all(self):
        rid, tid = self.working()
        self.note(tid, "implementer", kind="info", text="told you")
        self.note(tid, "implementer", text="rule on this")
        self.submit_and_record(tid)
        for role, purpose in (("planner", "ruling"), ("implementer", "implement"), ("reviewer", "review")):
            seen = self.s.act_session(self.session(rid, role, purpose, tid), "get_task")
            self.assertEqual([(n["kind"], n["status"]) for n in seen["notes"]], [("info", "told"), ("ruling", "open")])
            self.assertEqual("rulings" in seen, role == "planner")
        self.assertEqual(list(seen)[-1], "task", "the long spec stays last: a harness may cut a result's middle")
        self.assertIn("only informs you", self.refused("planner", "rule_note", task_id=tid, note_id="M-1",
                                                       verdict="let_through", reason="r"))
        every = self.do("planner", "get_requirement", requirement_id=rid)["notes"]
        self.assertEqual([(n["part"], n["text"]) for n in every], [(tid, "told you"), (tid, "rule on this")])
        self.assertNotIn("notes", self.do("reviewer", "get_requirement", requirement_id=rid))

    def test_leaving_a_note_or_ruling_on_one_is_progress(self):
        rid, tid = self.working()
        token = self.session(rid, "implementer", "implement", tid)
        self.s.act_session(token, "leave_note", kind="person", text="only the person can say")
        self.assertTrue(self.do("system", "end_session", requirement_id=rid, token=token, ok=True)["progressed"])
        self.hold(tid)
        token = self.session(rid, "planner", "ruling", tid)
        self.s.act_session(token, "rule_note", note_id="M-1", verdict="let_through", reason="go on")
        self.assertTrue(self.do("system", "end_session", requirement_id=rid, token=token, ok=True)["progressed"])


class Guards(StoreCase):
    def refused_times(self, n: int) -> tuple[str, str]:
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        for i in range(n):
            self.note(tid, "implementer", text=f"again {i}")
            self.submit_and_record(tid, f"sha{i}")
            self.rule(tid, verdict="refuse", reason="no")
        self.note(tid, "implementer", text="once more")
        self.submit_and_record(tid, "last")
        return rid, tid

    def test_after_two_refusals_the_next_ruling_is_let_through_or_ask(self):
        rid, tid = self.refused_times(MAX_REFUSALS)
        (note,) = self.s.blocking_notes(tid)
        msg = self.refused("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="refuse", reason="no")
        self.assertIn(f"you refused {MAX_REFUSALS} notes on this task already", msg)
        self.assertEqual(self.s.task(tid)["round"], 0)
        token = self.session(rid, "planner", "ruling", tid)
        self.assertEqual(self.s.act_session(token, "get_task")["rulings"]["refusals_left"], 0)
        self.assertEqual(self.do("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="let_through",
                                 reason="it stands")["task_status"], "in_review")

    def test_once_the_person_answered_the_planner_may_refuse_again(self):
        rid, tid = self.refused_times(MAX_REFUSALS)
        (note,) = self.s.blocking_notes(tid)
        asked = self.do("planner", "escalate", task_id=tid, question="要照它的做法吗？", options=["照它的", "不要"])
        self.answer(asked["decision_id"], 1, note="不要动那个文件")
        result = self.do("planner", "rule_note", task_id=tid, note_id=note["id"], verdict="refuse",
                         reason="the person said no", quote="不要动那个文件")
        self.assertEqual(result["task_status"], "rework")
        self.assertEqual(self.s.task(tid)["round"], 0)

    def test_refusals_are_counted_per_task(self):
        rid, tid = self.refused_times(MAX_REFUSALS)
        rid2, tid2 = self.refused_times(1)
        (note,) = self.s.blocking_notes(tid2)
        self.do("planner", "rule_note", task_id=tid2, note_id=note["id"], verdict="refuse", reason="no")

    def test_a_task_that_keeps_stopping_for_the_planner_reaches_the_person(self):
        # Nothing here is refused, and nothing is a round: an implementer that leaves a note and submits nothing,
        # and a planner that lets it through every time, would go round for ever.
        rid, tid = self.approved()
        self.do("system", "start_work", task_id=tid)
        for i in range(MAX_NOTED):
            self.note(tid, "implementer", text=f"what about {i}?")
            self.assertEqual(self.rule(tid, verdict="let_through")["task_status"], "in_progress")
        note = self.note(tid, "implementer", text="and what about this?")
        self.hold(tid)
        msg = self.refused("planner", "rule_note", task_id=tid, note_id=note, verdict="let_through", reason="r")
        self.assertIn(f"stopped for your ruling {MAX_NOTED + 1} times", msg)
        self.assertIn("escalate", msg)
        asked = self.do("planner", "escalate", task_id=tid, question="这部分一直定不下来，要继续吗？", options=["继续", "换个做法"])
        self.answer(asked["decision_id"], 0)
        self.assertEqual(self.s.task(tid)["noted_n"], 0, "the person has heard of it: the count starts over")
        self.do("planner", "rule_note", task_id=tid, note_id=note, verdict="let_through", reason="the person said go on")


def plan_of(case: StoreCase, *parts: dict, said: str = "") -> tuple[str, dict]:
    """`said`: a turn of the person's in the conversation before the plan (design 5.13). The first part holds it
    as a check that quotes them: a check that comes from the person's own words."""
    rid = case.submit()
    tasks = list(parts)
    if said:
        case.do("human", "say", requirement_id=rid, text=said)
        case.do("planner", "get_requirement", requirement_id=rid)
        settle(case.s, rid)
        tasks[0] = {**tasks[0], "checks_from_person": [{"text": said, "quote": said}]}
    ids = case.do("planner", "create_plan", requirement_id=rid, summary="说明", tasks=tasks)["parts"]
    case.do("human", "approve_plan", requirement_id=rid)
    return rid, ids


class Powers(StoreCase):
    def two(self, said: str = "") -> tuple[str, str, str]:
        rid, ids = plan_of(self, bare("a", files=["a.py"]), bare("b", files=["b.py"], depends_on=["a"]), said=said)
        return rid, ids["a"], ids["b"]

    # --- revise_spec (D14) ----------------------------------------------------------------------

    def test_a_spec_is_revised_at_any_time_with_no_cap_and_every_revision_is_kept(self):
        rid, a, b = self.two()
        self.do("system", "start_work", task_id=a)
        long = "Build a, and write every public function's signature here: " + "f(x) -> y; " * 200
        made = self.do("planner", "revise_spec", requirement_id=rid, part=a, old="Build a.", new=long,
                       reason="the implementer asked what the interface is")
        self.assertEqual((made["revision"], self.s.task(a)["spec"]), (1, long), "the whole spec, far over 600 characters")
        (kept,) = self.s.spec_revisions(a)
        self.assertEqual((kept["old"], kept["new"], kept["reason"]),
                         ("Build a.", long, "the implementer asked what the interface is"))
        (change,) = self.s.plan_changes(rid)
        self.assertEqual((change["kind"], change["task_id"]), ("spec", a))

    def test_a_revision_says_why_and_replaces_exact_text(self):
        rid, a, b = self.two()
        self.assertIn("say why", self.refused("planner", "revise_spec", requirement_id=rid, part=a, old="Build a.",
                                              new="Build a well."))
        self.assertIn("exactly once", self.refused("planner", "revise_spec", requirement_id=rid, part=a, old="Build z.",
                                                   new="x", reason="r"))
        self.assertIn("cannot be left empty", self.refused("planner", "revise_spec", requirement_id=rid, part=a,
                                                           old="Build a.", new=" ", reason="r"))
        self.assertIn("not a part of this plan", self.refused("planner", "revise_spec", requirement_id=rid, part="T-9",
                                                              old="x", new="y", reason="r"))

    def test_a_spec_is_revised_only_once_the_person_approved_the_plan(self):
        rid = self.submit()
        ids = self.do("planner", "create_plan", requirement_id=rid, summary="说明", tasks=[bare("a")])["parts"]
        self.assertIn("`awaiting_approval`", self.refused("planner", "revise_spec", requirement_id=rid, part=ids["a"],
                                                          old="Build a.", new="x", reason="r"))

    # --- set_check (D5) -------------------------------------------------------------------------

    def test_the_planner_adds_changes_moves_and_drops_checks_it_wrote(self):
        rid, a, b = self.two()
        added = self.do("planner", "set_check", requirement_id=rid, op="add", part=a, text="it logs.",
                        reason="missed it")["check_id"]
        self.do("planner", "set_check", requirement_id=rid, op="change", check_id=added, text="it logs every call.",
                reason="sharper")
        self.do("planner", "set_check", requirement_id=rid, op="move", check_id=added, part=b, reason="b does the logging")
        self.assertEqual([c["text"] for c in self.s.checks(b)][-1], "it logs every call.")
        self.do("planner", "set_check", requirement_id=rid, op="drop", check_id=added, reason="not needed after all")
        self.assertEqual(len(self.s.checks(b)), 2)
        self.assertEqual([json.loads(c["what"])["op"] for c in self.s.plan_changes(rid)], ["add", "change", "move", "drop"])
        self.assertEqual({c["kind"] for c in self.s.plan_changes(rid)}, {"check"})

    def test_a_change_to_the_checks_says_why_and_a_part_keeps_two(self):
        rid, a, b = self.two()
        first = self.check_ids(a)[0]
        self.assertIn("give the reason", self.refused("planner", "set_check", requirement_id=rid, op="drop",
                                                      check_id=first, reason=" "))
        self.assertIn("needs at least two", self.refused("planner", "set_check", requirement_id=rid, op="drop",
                                                         check_id=first, reason="r"))
        self.assertIn("needs at least two", self.refused("planner", "set_check", requirement_id=rid, op="move",
                                                         check_id=first, part=b, reason="r"))
        self.assertEqual(len(self.s.checks(a)), 2, "a refused change changed nothing")
        self.assertIn("must be add, change", self.refused("planner", "set_check", requirement_id=rid, op="delete",
                                                          check_id=first, reason="r"))
        self.assertIn("not an active check", self.refused("planner", "set_check", requirement_id=rid, op="change",
                                                          check_id="C-99", text="x", reason="r"))

    def test_no_agent_drops_changes_or_moves_a_check_the_person_wrote(self):
        rid, a, b = self.two(said="a 的结果保留两位小数")
        theirs = next(c["id"] for c in self.s.checks(a) if c["from_person"])
        for op, extra, verb in (("drop", {}, "drop"), ("change", {"text": "三位小数"}, "change"),
                                ("move", {"part": b}, "move")):
            msg = self.refused("planner", "set_check", requirement_id=rid, op=op, check_id=theirs, reason="r", **extra)
            self.assertIn(f"comes from the person's own words: no agent can {verb} it", msg)
        self.assertEqual(self.s.checks(a)[-1]["text"], "a 的结果保留两位小数")
        self.assertEqual(self.s.plan_changes(rid), [])

    def test_a_check_the_planner_drew_from_the_persons_words_is_theirs(self):
        rid, a, b = self.two()
        self.assertIn("not copied exactly", self.refused("planner", "set_check", requirement_id=rid, op="add", part=a,
                                                         text="it reports errors.", reason="r", quote="要报告错误"))
        made = self.do("planner", "set_check", requirement_id=rid, op="add", part=a, text="it reports errors.",
                       reason="they asked for it", quote="参数不合法时要报错")["check_id"]
        row = next(c for c in self.s.checks(a) if c["id"] == made)
        self.assertEqual((row["source"], row["from_person"], row["quote"]), ("planner", 1, "参数不合法时要报错"))
        self.assertIn("no agent can drop it", self.refused("planner", "set_check", requirement_id=rid, op="drop",
                                                           check_id=made, reason="r"))
        seen = self.do("planner", "get_requirement", requirement_id=rid)["plans"][0]["checks"]
        self.assertEqual([c["from_person"] for c in seen], [False, False, True])

    def test_only_the_persons_later_words_replace_their_check(self):
        rid, a, b = self.two(said="a 的结果保留两位小数")
        theirs = next(c["id"] for c in self.s.checks(a) if c["from_person"])
        for quote in ("参数不合法时要报错", "保留两位小数", ""):  # the requirement, the check itself, nothing
            msg = self.refused("planner", "set_check", requirement_id=rid, op="replace", check_id=theirs,
                               text="a 的结果保留三位小数。", reason="r", quote=quote)
            self.assertIn("Only the person's later words can", msg)
        asked = self.do("planner", "escalate", requirement_id=rid, question="两位小数不够用，可以改成三位吗？",
                        options=["改成三位", "保持两位"])
        self.answer(asked["decision_id"], 0, note="可以，三位小数")
        made = self.do("planner", "set_check", requirement_id=rid, op="replace", check_id=theirs,
                       text="a 的结果保留三位小数。", reason="the person agreed", quote="可以，三位小数")["check_id"]
        old = next(c for c in self.s.checks(a, active_only=False) if c["id"] == theirs)
        self.assertEqual((old["status"], old["replaced_by"], old["void_quote"]), ("replaced", made, "可以，三位小数"))
        new = next(c for c in self.s.checks(a) if c["id"] == made)
        self.assertEqual((new["text"], new["from_person"], new["quote"]), ("a 的结果保留三位小数。", 1, "可以，三位小数"))

    def test_the_option_the_person_picked_counts_as_their_later_words(self):
        rid, a, b = self.two(said="a 的结果保留两位小数")
        theirs = next(c["id"] for c in self.s.checks(a) if c["from_person"])
        asked = self.do("planner", "escalate", requirement_id=rid, question="可以改成三位吗？",
                        options=["改成三位小数", "保持两位"])
        self.answer(asked["decision_id"], 0)  # no note: they only picked
        self.assertIn("Only the person's later words can", self.refused(
            "planner", "set_check", requirement_id=rid, op="replace", check_id=theirs, text="三位。", reason="r",
            quote="保持两位"), "an option they did not pick is nobody's word")
        self.do("planner", "set_check", requirement_id=rid, op="replace", check_id=theirs, text="a 的结果保留三位小数。",
                reason="the person agreed", quote="改成三位小数")

    def test_replace_is_for_the_persons_checks_and_change_for_the_planners(self):
        rid, a, b = self.two()
        self.assertIn("use `change`", self.refused("planner", "set_check", requirement_id=rid, op="replace",
                                                   check_id=self.check_ids(a)[0], text="x", reason="r", quote="页码从 1"))

    def test_checks_are_changed_only_while_the_work_is_under_way(self):
        rid = self.submit()
        ids = self.do("planner", "create_plan", requirement_id=rid, summary="说明", tasks=[bare("a")])["parts"]
        self.assertIn("only while its work is under way", self.refused(
            "planner", "set_check", requirement_id=rid, op="add", part=ids["a"], text="x", reason="r"))

    # --- amend_plan (D4) ------------------------------------------------------------------------

    def test_the_planner_adds_a_part_voids_one_not_started_and_changes_dependencies(self):
        rid, ids = plan_of(self, bare("a"), bare("b", depends_on=["a"]), bare("c"))
        self.do("system", "start_work", task_id=ids["a"])
        made = self.do("planner", "amend_plan", requirement_id=rid, reason="c is not needed; d does its work after a",
                       add=[bare("d", depends_on=[ids["a"]]), bare("e", depends_on=["d"])], void=[ids["c"]],
                       depends=[{"part": ids["b"], "depends_on": [ids["a"], "d"]}])
        d, e = made["added"]["d"], made["added"]["e"]
        self.assertEqual(self.s.task(ids["c"])["status"], "void")
        self.assertEqual((self.s.task(d)["status"], json.loads(self.s.task(d)["depends_on"])), ("todo", [ids["a"]]))
        self.assertEqual(json.loads(self.s.task(e)["depends_on"]), [d])
        self.assertEqual(json.loads(self.s.task(ids["b"])["depends_on"]), [ids["a"], d])
        self.assertEqual(len(self.s.checks(d)), 2)
        (change,) = self.s.plan_changes(rid)
        self.assertEqual((change["kind"], json.loads(change["what"])["voided"]), ("plan", [ids["c"]]))
        self.assertIn("waits for the parts it depends on", self.refused("system", "start_work", task_id=d))

    def test_a_part_already_started_is_not_voided_nor_given_new_dependencies(self):
        rid, ids = plan_of(self, bare("a"), bare("b"))
        self.do("system", "start_work", task_id=ids["a"])
        msg = self.refused("planner", "amend_plan", requirement_id=rid, reason="r", void=[ids["a"]],
                           depends=[{"part": ids["a"], "depends_on": [ids["b"]]}])
        self.assertIn("only a part not yet started is voided", msg)
        self.assertIn("only a part not yet started gets new dependencies", msg)
        self.assertEqual(self.s.task(ids["a"])["status"], "in_progress")

    def test_an_amended_plan_is_still_a_plan(self):
        rid, ids = plan_of(self, bare("a"), bare("b", depends_on=["a"]))
        a, b = ids["a"], ids["b"]
        for args, why in (
                ({"void": [a]}, f"{b} depends on {a}, which this call voids"),
                ({"depends": [{"part": a, "depends_on": [b]}]}, "go round in a circle"),
                ({"depends": [{"part": a, "depends_on": ["T-9"]}]}, "T-9, which is not a part of this plan"),
                ({"add": [bare("c", checks=["one"])]}, "needs at least two acceptance checks"),
                ({"add": [bare("c"), bare("c")]}, "the name c is taken"),
                ({"void": [a, b]}, "left with no part"),
                ({}, "nothing to change")):
            with self.subTest(args=args):
                self.assertIn(why, self.refused("planner", "amend_plan", requirement_id=rid, reason="r", **args))
        self.assertIn("give the reason", self.refused("planner", "amend_plan", requirement_id=rid, reason=" ", void=[b]))
        self.assertEqual([t["status"] for t in self.s._plan_tasks(rid)], ["todo", "todo"], "all or nothing")

    def test_once_the_whole_is_under_review_the_plan_is_closed(self):
        rid, ids = plan_of(self, bare("a"))
        self.do("system", "start_work", task_id=ids["a"])
        self.submit_and_record(ids["a"])
        self.do("system", "merge", task_id=ids["a"])
        self.do("system", "create_integration", requirement_id=rid, sha="whole")
        msg = self.refused("planner", "amend_plan", requirement_id=rid, reason="r", add=[bare("b")])
        self.assertIn("the plan is closed", msg)
        self.assertIn("set_check", msg)

    def test_a_requirement_with_one_task_has_no_plan_to_amend(self):
        rid, tid = self.approved()
        self.assertIn("no plan of parts", self.refused("planner", "amend_plan", requirement_id=rid, reason="r",
                                                       void=[tid]))

    def test_decision_19_a_part_whose_conflict_nobody_resolved_is_voided_and_planned_again(self):
        rid, ids = plan_of(self, bare("a"), bare("b"))
        for name in ("a", "b"):
            self.do("system", "start_work", task_id=ids[name])
            self.submit_and_record(ids[name], f"sha-{name}")
        self.do("system", "merge", task_id=ids["a"])
        self.do("system", "record_conflict", task_id=ids["b"], files=["shared.py"], conflict_with=[ids["a"]])
        self.note(ids["b"], "implementer", text="the two sides cannot both be kept")
        self.hold(ids["b"])
        made = self.do("planner", "amend_plan", task_id=ids["b"], reason="b is redone on top of a",
                       void=[ids["b"]], add=[bare("b2", depends_on=[ids["a"]])])
        self.assertEqual(self.s.task(ids["b"])["status"], "void")
        (note,) = self.s.memos(rid)
        self.assertEqual((note["status"], note["verdict"], note["reason"]), ("ruled", "void", "b is redone on top of a"))
        self.do("system", "start_work", task_id=made["added"]["b2"])

    # --- the report tells the person (decision 7) -----------------------------------------------

    def delivered_with(self, change) -> tuple[str, str]:
        rid, ids = plan_of(self, bare("a"))
        self.do("system", "start_work", task_id=ids["a"])
        change(rid, ids["a"])
        self.submit_and_record(ids["a"])
        self.do("system", "merge", task_id=ids["a"])
        integ = self.do("system", "create_integration", requirement_id=rid, sha="whole")["task_id"]
        self.do("reviewer", "finish_review", task_id=integ, verdict="approve")
        self.do("system", "merge", task_id=integ)
        return rid, integ

    def test_the_report_must_tell_the_person_what_the_planner_changed(self):
        rid, integ = self.delivered_with(lambda rid, a: self.do(
            "planner", "set_check", requirement_id=rid, op="add", part=a, text="it logs.", reason="missed it"))
        seen = self.do("planner", "get_requirement", requirement_id=rid)["plan_changes"]
        self.assertEqual([(c["kind"], c["reason"], c["in_a_report"]) for c in seen], [("check", "missed it", False)])
        msg = self.refused("planner", "write_report", requirement_id=rid, text="交付了。")
        self.assertIn("you changed the plan 1 time(s) after the person approved it", msg)
        self.do("planner", "write_report", requirement_id=rid, text="交付了。", plan_changes="我多加了一条：它会记日志。")
        self.assertEqual(self.s.requirement(rid)["report"], "交付了。\n\n我多加了一条：它会记日志。")
        self.assertTrue(self.do("planner", "get_requirement", requirement_id=rid)["plan_changes"][0]["in_a_report"])

    def test_more_rounds_are_kept_but_need_no_line_in_the_report(self):
        rid, integ = self.delivered_with(lambda rid, a: self.do(
            "planner", "extend_rounds", task_id=a, reason="a large part"))
        self.assertEqual([c["kind"] for c in self.s.plan_changes(rid)], ["rounds"])
        self.do("planner", "write_report", requirement_id=rid, text="交付了。")

    def test_a_plan_nobody_changed_needs_nothing_more_in_its_report(self):
        rid, integ = self.delivered_with(lambda rid, a: None)
        self.do("planner", "write_report", requirement_id=rid, text="交付了。")
        self.assertEqual(self.s.requirement(rid)["report"], "交付了。")

    # --- a defect from the person's own words ---------------------------------------------------

    def test_a_defect_from_the_persons_words_goes_only_by_their_later_words(self):
        rid, integ = self.delivered_with(lambda rid, a: None)
        self.do("planner", "write_report", requirement_id=rid, text="交付了。")
        self.do("human", "send_back", requirement_id=rid, text="结果要保留两位小数，现在是整数")
        self.s.db.execute("UPDATE feedback SET refreshed = 1")
        filed = self.do("planner", "file_feedback", task_id=integ, defects=[
            {"check_id": "person", "file": "a.py", "summary": "no decimals", "quote": "保留两位小数"}])["defects"]
        note = self.note(integ, "implementer", text="the data has no decimals to keep", defect_id=filed[0])
        self.hold(integ)
        for quote in ("保留两位小数", "参数不合法时要报错"):  # the send-back itself, the requirement: both came before
            msg = self.refused("planner", "rule_note", task_id=integ, note_id=note, verdict="let_through",
                               reason="cannot be done", quote=quote)
            self.assertIn(f"{filed[0]} comes from the person's own words", msg)
        self.do("planner", "rule_note", task_id=integ, note_id=note, verdict="refuse", reason="they asked for it")
        self.assertEqual(self.s.defects(integ)[0]["status"], "open", "upholding it needs nobody's leave")
        self.s.db.execute("UPDATE tasks SET status = 'noted', resume_status = 'rework' WHERE id = ?", (integ,))
        self.assertIn("comes from the person's own words", self.refused(
            "planner", "dismiss_defect", task_id=integ, defect_id=filed[0], reason="r", quote="保留两位小数"))
        asked = self.do("planner", "escalate", task_id=integ, question="数据本身没有小数，还要保留两位吗？",
                        options=["不用保留了", "还是要"])
        self.answer(asked["decision_id"], 0)
        self.do("planner", "dismiss_defect", task_id=integ, defect_id=filed[0], reason="the person let it go",
                quote="不用保留了")
        self.assertEqual(self.s.defects(integ)[0]["closed_by"], "planner")


class OldStores(StoreCase):
    def test_a_store_made_before_these_stages_gets_its_columns_and_tables(self):
        self.s.close()
        os.remove(self.path)
        db = sqlite3.connect(self.path)
        db.executescript("""
            CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE requirements (id TEXT PRIMARY KEY, text TEXT NOT NULL, status TEXT NOT NULL, report TEXT,
                created REAL NOT NULL, summary TEXT);
            CREATE TABLE tasks (id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL, title TEXT NOT NULL, spec TEXT NOT NULL,
                files TEXT NOT NULL, status TEXT NOT NULL, round INTEGER NOT NULL DEFAULT 0, round_limit INTEGER NOT NULL,
                ruling INTEGER NOT NULL DEFAULT 0, ruled INTEGER NOT NULL DEFAULT 0, resume_status TEXT,
                pending_summary TEXT, pending_submission TEXT, summary TEXT, kind TEXT, name TEXT, depends_on TEXT,
                review_first INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE checks (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active');
            INSERT INTO requirements VALUES ('R-1', '要保留两位小数', 'approved', NULL, 1.0, NULL);
            INSERT INTO tasks (id, requirement_id, title, spec, files, status, round_limit)
                VALUES ('T-1', 'R-1', 't', 's', '[]', 'in_progress', 4);
            INSERT INTO checks VALUES ('C-1', 'T-1', '保留两位小数', 'human', 'active');
            INSERT INTO checks VALUES ('C-2', 'T-1', 'it works', 'planner', 'active');
            INSERT INTO checks VALUES ('C-3', 'T-1', 'it runs', 'planner', 'active');
        """)
        db.commit()
        db.close()
        self.s = Store(self.path)
        self.assertEqual((self.s.task("T-1")["noted_n"], self.s.task("T-1")["redo"]), (0, 0))
        self.assertEqual(self.s.memos("R-1"), [])
        # A check the person wrote before the columns existed is theirs all the same.
        self.assertIn("comes from the person's own words", self.refused(
            "planner", "set_check", requirement_id="R-1", op="drop", check_id="C-1", reason="r"))
        self.do("planner", "set_check", requirement_id="R-1", op="drop", check_id="C-3", reason="r")
        self.note("T-1", "implementer", text="works on an old store")
        self.assertEqual(self.hold("T-1")["status"], "noted")


class Words(unittest.TestCase):
    def test_only_the_planner_is_shown_escalate(self):
        for (role, purpose), names in tools.BY_PURPOSE.items():
            with self.subTest(role=role, purpose=purpose):
                if role != "planner":
                    self.assertNotIn("escalate", names)
                self.assertNotIn("dispute_defect", names)
                self.assertNotIn("rule_dispute", names)
        for purpose in ("implement", "resolve", "review"):
            role = "reviewer" if purpose == "review" else "implementer"
            self.assertIn("leave_note", tools.tools_for(role, purpose))
            self.assertNotIn("escalate", prompts.BY_PURPOSE[purpose])
            self.assertIn("leave_note", prompts.BY_PURPOSE[purpose])
        self.assertNotIn("dispute_defect", prompts.IMPLEMENT)

    def test_the_planner_rules_with_its_powers_at_hand(self):
        shown = tools.tools_for("planner", "ruling")
        for name in ("rule_note", "dismiss_defect", "extend_rounds", "revise_spec", "set_check", "amend_plan",
                     "escalate"):
            self.assertIn(name, shown)
            self.assertIn(name, prompts.RULING)
        self.assertIn("must_ask_the_person_first", prompts.RULING)
        self.assertIn("none of them does anything", tools.TOOLS["escalate"]["description"])
        self.assertNotIn("600", tools.TOOLS["revise_spec"]["description"])
        self.assertIn("plan_changes", prompts.REPORT)

    def test_every_tool_shown_exists_and_every_tool_is_shown_to_someone(self):
        shown = {n for names in tools.BY_PURPOSE.values() for n in names} | {"create_task"}
        self.assertEqual(shown, set(tools.TOOLS))
        self.assertNotIn(CHECKS[0], prompts.RULING)  # the prompts stay fixed text: nothing of a task in them


if __name__ == "__main__":
    unittest.main()
