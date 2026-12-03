"""v0.12, stage 3 (design 5.13): the conversation between the person and the planner. With the fake harness and no
model.

Replays, each a whole requirement through the real scheduler and the command line:

    AsksTwice      the planner asks twice and then says the direction is settled; the person answers each time;
                   the plan is made and approved; the work is delivered. Each later round loads the earlier session
    SaysStart      the person says "start" while the planner still has questions: a further question before the
                   plan is refused; the planner plans with its assumptions written into the summary; the person
                   still approves
    LateSentence   the person adds a sentence late, before approval, that changes what must be built: the plan
                   they approve holds it as a check that quotes them, and no agent can drop that check
    Disagrees      the person does not agree with the plan shown and says why: that plan is voided, the planner
                   plans again, and the person approves the changed plan
    CannotLoad     the planner's earlier session cannot be loaded: a new session reads the stored conversation
    OldStore       a store made before this stage, with a requirement that was waiting for approval

The store's rules, with no harness:

    Talk           who may say what and when; what waits for whom; the person's turns can be quoted
    Removed        `replan` and the extras of `approve_plan` are gone; approving with nothing still works
    Words          the tool lists and the prompts

Run:  python3 -m unittest tests.test_v012_talk -v
"""

from __future__ import annotations

import glob
import json
import os
import sqlite3
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands import adapters, prompts, store as store_module, tools  # noqa: E402
from freehands.adapters import fake  # noqa: E402
from freehands.store import AWAITING, TALKING, RuleError, Store  # noqa: E402
from freehands.web import timeline  # noqa: E402
from tests import scenarios  # noqa: E402
from tests.test_rules import CHECKS, StoreCase, scan  # noqa: E402
from tests.test_v012_stage0 import Flow as Stage0Flow, evidence, lang_part  # noqa: E402
from tests.test_v012_stage0 import implementer, reviewer  # noqa: E402,F401  (the scripted agents of the other roles)

M = "fake:tests.test_v012_talk:"
REQ = "让问候支持更多语言。"
Q1 = "要加哪几种语言？"
Q2 = "法语的问候用正式的还是随意的？"
A1 = "先加法语。"
A2 = "用正式的，bonjour。"
LATE = "对了，德语也必须一起加上。"
OBJECTION = "不同意：德语也要加，两种语言一起交付。"


def case() -> str:
    return os.environ.get("FH_CASE", "")


# --- the scripted planner --------------------------------------------------------------------------

def said_by_person(view: dict) -> list[str]:
    return [t["text"] for t in view["conversation"]["turns"] if t["who"] == "person" and t["kind"] == "say"]


def planner(agent) -> str:
    if agent.purpose == "converse":
        return converse(agent)
    if agent.purpose == "plan":
        return plan(agent)
    return scenarios.planner(agent)  # the report


def converse(agent) -> str:
    """One turn of the planner's. It decides from the stored conversation alone, as a new session must; what it
    remembers of an earlier session it loaded (`agent.memory`) is only recorded, so a test can tell the two apart."""
    view = agent.call("get_requirement")
    talk = view["conversation"]
    said = said_by_person(view)
    asked = [t["text"] for t in talk["turns"] if t["who"] == "planner" and t["kind"] == "ask"]
    evidence(agent, {"resumed": agent.resumed, "remembered": agent.memory.get("rounds", 0), "read": len(talk["turns"]),
                     "start": talk["person_said_start"]})
    agent.memory["rounds"] = agent.memory.get("rounds", 0) + 1
    questions = {"twice": [Q1, Q2], "start": [Q1, Q2], "late": [Q1], "load": [Q1, Q2]}.get(case(), [])
    if talk["person_said_start"]:
        if len(asked) < len(questions):  # it still has a question, and tries: the store says no
            refusal = agent.try_call("reply", kind="ask", text=questions[len(asked)])
            evidence(agent, {"refused": refusal})
        agent.call("reply", kind="settled", reading="\n".join([view["requirement"]["text"], *said,
                                                              "假设：法语的问候用正式的 bonjour。"]))
        return "settled"
    if len(asked) < len(questions) and len(said) >= len(asked) and not view["plans"]:
        agent.call("reply", kind="ask", text=questions[len(asked)])
        return "asked"
    agent.call("reply", kind="settled", reading="\n".join([view["requirement"]["text"], *said]))
    return "settled"


def plan(agent) -> str:
    """The plan follows what the person said: German too when they asked for it, and a check that quotes them for
    every turn of theirs that says what must be built."""
    view = agent.call("get_requirement")
    talk = view["conversation"]
    said = said_by_person(view)
    evidence(agent, {"resumed": agent.resumed, "reading": talk["your_reading"]})
    parts = [lang_part("fr")]
    if any("德语" in s for s in said):
        parts.append(lang_part("de"))
    for s in said:
        if "德语" in s:  # what they added or corrected: theirs, with their words
            parts[-1] = {**parts[-1], "checks_from_person": [{"text": "德语的问候和法语的一起交付。", "quote": s}]}
    summary = "做完之后，问候多出" + ("法语和德语" if len(parts) > 1 else "法语") + "。"
    if talk["person_said_start"]:
        summary += "\n\n**需要你确认的假设**\n- 你没有说法语用哪种问候，我按正式的 bonjour 做。"
    if any(t["status"] == "void" for t in view["plans"]):
        summary += "\n\n和上一版不同：按你说的，加上了德语。"
    made = agent.call("create_plan", summary=summary, tasks=parts)
    return str(len(made["parts"]))


for _scripted in (planner, converse):
    _scripted.converses = True  # these take part in the conversation; the fake does not settle for them


def settles_at_once(agent) -> str:
    """A planner written without the conversation in mind: the fake settles for it (adapters/fake.py)."""
    if agent.purpose == "plan":
        return plan(agent)
    return scenarios.planner(agent)


# --- the replays ----------------------------------------------------------------------------------

class Flow(Stage0Flow):
    AGENTS = M

    def talk(self) -> list[tuple[str, str, str]]:
        return [(t["who"], t["kind"], t["text"]) for t in self.store().turns("R-1")]

    def planner_sessions(self) -> list[dict]:
        return [s for s in self.store().sessions("R-1") if s["role"] == "planner"]

    def refused(self) -> list[tuple[str, str]]:
        return [(e["action"], json.loads(e["detail"])["refused"]) for e in self.store().events() if not e["ok"]]

    def status(self) -> str:
        return self.store().requirement("R-1")["status"]

    def submit(self, **env) -> str:
        os.environ.update(**env)
        return self.ok("submit", REQ)


class AsksTwice(Flow):
    SHARED = True

    def build(self):
        self.submit(FH_CASE="twice")
        self.first = self.run_to(3)  # the planner asked: a person is needed
        self.after_first = self.status()
        self.ok("say", "R-1", A1)
        self.second = self.run_to(3)
        self.ok("say", "R-1", A2)
        self.planned = self.run_to(3)  # settled, planned: the plan waits for approval
        self.after_plan = self.status()
        self.shown = self.ok("talk", "R-1")
        self.ok("approve", "R-1")
        self.out = self.run_to(3)  # delivered: the person accepts or sends it back

    def test_run_stops_for_the_person_each_time_the_planner_asked(self):
        self.assertEqual(self.after_first, TALKING)
        self.assertIn("WAITING FOR A PERSON — the planner asks about R-1", self.first)
        self.assertIn(Q1, self.first)
        self.assertIn("freehands say R-1", self.first)
        self.assertIn("freehands start R-1", self.first)
        self.assertIn(Q2, self.second)
        self.assertEqual(self.after_plan, "awaiting_approval")

    def test_every_turn_is_stored_verbatim_and_in_order(self):
        self.assertEqual(self.talk(), [("planner", "ask", Q1), ("person", "say", A1), ("planner", "ask", Q2),
                                       ("person", "say", A2)])

    def test_the_plan_is_made_and_approved_and_the_work_delivered(self):
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], AWAITING, self.out)
        self.assertIn('LANGS = ["en", "fr"]', self.main_file("registry.py"))
        self.assertEqual(self.refused(), [])

    def test_no_question_was_asked_the_old_way(self):
        self.assertEqual(self.store().decisions("R-1"), [])
        self.assertEqual(self.events("escalate"), [])

    def test_the_planner_spoke_in_sessions_of_their_own_then_planned(self):
        self.assertEqual([s["purpose"] for s in self.planner_sessions()],
                         ["converse", "converse", "converse", "plan", "report"])

    def test_each_later_round_went_on_from_the_earlier_session(self):
        before_plan = [s for s in self.planner_sessions() if s["purpose"] in ("converse", "plan")]
        self.assertEqual([bool(s["resumed"]) for s in before_plan], [False, True, True, True])
        self.assertEqual(len({s["harness_session"] for s in before_plan}), 1)
        seen = self.seen("converse")
        self.assertEqual([(e["resumed"], e["remembered"]) for e in seen if "resumed" in e],
                         [(False, 0), (True, 1), (True, 2)])
        # The report is another matter: a new session, as before.
        self.assertFalse(self.planner_sessions()[-1]["resumed"])
        self.assertIn("went on from its earlier session", self.planned)

    def test_the_planners_reading_is_kept_as_a_thing_of_its_own(self):
        s = self.store()
        self.assertEqual(s.reading("R-1"), "\n".join([REQ, A1, A2]))
        self.assertEqual(len(s.readings("R-1")), 1)
        self.assertEqual(self.seen("plan")[0]["reading"], s.reading("R-1"))
        # A reading is not a turn: nothing of it is said to the person.
        self.assertNotIn(s.reading("R-1"), [t[2] for t in self.talk()])

    def test_those_who_build_and_check_read_what_the_person_said(self):
        view = self.store().act("scheduler", "system", "get_task", task_id="T-1")
        self.assertEqual(view["conversation"], [{"who": "planner", "text": Q1}, {"who": "person", "text": A1},
                                                {"who": "planner", "text": Q2}, {"who": "person", "text": A2}])

    def test_the_command_line_shows_one_conversation(self):
        for line in (f"you: {REQ}", f"FreeHands: {Q1}", f"you: {A1}", f"FreeHands: {Q2}", f"you: {A2}"):
            self.assertIn(line, self.shown)
        self.assertIn("freehands approve R-1", self.shown)

    def test_the_page_shows_two_voices_and_no_third(self):
        items = timeline.conversation(self.store(), "R-1")
        talk = [(i["who"], i["kind"], i.get("text") or i.get("summary")) for i in items
                if i["kind"] in ("requirement", "ask", "say")]
        self.assertEqual(talk, [("human", "requirement", REQ), ("freehands", "ask", Q1), ("human", "say", A1),
                                ("freehands", "ask", Q2), ("human", "say", A2)])
        self.assertEqual({i["who"] for i in items}, {"human", "freehands"})
        self.assertEqual([i["status"] for i in items if i["kind"] == "ask"], ["answered", "answered"])
        # The reading is the planner's own: it is in the work log, not in the conversation.
        self.assertFalse([i for i in items if self.store().reading("R-1") in str(i.get("text"))])
        log = [i for i in timeline.timeline(self.store(), "R-1") if i["kind"] == "say"]
        self.assertIn("认为方向定了，写下它对需求的理解", [i["verb"] for i in log])

    def test_the_status_report_counts_the_conversation(self):
        out = self.ok("status", "R-1")
        self.assertIn("conversation: the person spoke 2 time(s), the planner asked 2 time(s)", out)
        self.assertIn("went on from an earlier one: 3", out)


class SaysStart(Flow):
    SHARED = True

    def build(self):
        self.submit(FH_CASE="start")
        self.run_to(3)  # the planner asked its first question, and has another
        self.ok("start", "R-1")
        self.after_start = self.status()
        self.planned = self.run_to(3)
        self.after_plan = self.status()
        self.summary = self.store().requirement("R-1")["summary"]
        self.ok("approve", "R-1")
        self.out = self.run_to(3)

    def test_start_is_a_turn_of_the_persons_and_it_is_the_planners_turn_again(self):
        self.assertEqual(self.after_start, "draft")
        self.assertEqual(self.talk(), [("planner", "ask", Q1), ("person", "start", "")])
        self.assertTrue(self.seen("converse")[-2]["start"])

    def test_a_further_question_before_the_plan_is_refused(self):
        refused = self.refused()
        self.assertEqual([a for a, _ in refused], ["reply"])
        self.assertIn("the person said to start: ask nothing more before the plan", refused[0][1])
        self.assertIn("state every assumption", refused[0][1])
        self.assertIn(refused[0][1], self.seen("converse")[-1]["refused"])  # the planner was told so
        self.assertEqual(len([t for t in self.talk() if t[0] == "planner"]), 1)  # the refused one is not a turn

    def test_the_planner_plans_with_its_assumptions_in_the_summary(self):
        self.assertIn("需要你确认的假设", self.summary)
        self.assertIn("bonjour", self.summary)
        self.assertIn("假设：", self.store().reading("R-1"))

    def test_the_person_still_approves(self):
        self.assertEqual(self.after_plan, "awaiting_approval")
        self.assertIn("the plan for R-1 needs approval", self.planned)
        self.assertEqual(len(self.events("approve_plan", ok=True)), 1)
        self.assertEqual(self.status(), AWAITING, self.out)

    def test_start_cannot_be_said_twice_nor_once_the_plan_is_there(self):
        fresh = self.store()
        with self.assertRaises(RuleError) as caught:
            fresh.act("human", "human", "start", requirement_id="R-1")
        self.assertIn("\"start\" is said before the plan is made", str(caught.exception))


class LateSentence(Flow):
    SHARED = True

    def build(self):
        self.submit(FH_CASE="late")
        self.run_to(3)
        self.ok("say", "R-1", A1)
        self.ok("say", "R-1", LATE)  # nobody asked: the person adds it before the planner's next turn
        self.planned = self.run_to(3)
        self.plan_shown = self.ok("plan", "R-1")
        self.ok("approve", "R-1")
        s = self.store()
        theirs = next(c for t in s._active_tasks("R-1") for c in s.checks(t["id"]) if c["from_person"])
        self.kept = []  # once approved, the planner may change its own checks; not this one
        for op in ("drop", "change"):
            try:
                s.act("agy", "planner", "set_check", requirement_id="R-1", op=op, check_id=theirs["id"], text="x",
                      reason="r")
            except RuleError as refusal:
                self.kept.append(str(refusal))
        self.out = self.run_to(3)

    def test_both_turns_are_the_persons_words(self):
        self.assertEqual(self.talk(), [("planner", "ask", Q1), ("person", "say", A1), ("person", "say", LATE)])

    def test_the_plan_the_person_approves_holds_it_as_a_check_that_quotes_them(self):
        s = self.store()
        theirs = [c for t in s._active_tasks("R-1") for c in s.checks(t["id"]) if c["from_person"]]
        self.assertEqual([(c["text"], c["quote"]) for c in theirs], [("德语的问候和法语的一起交付。", LATE)])
        self.assertIn(f"[the person's words: \"{LATE}\"]", self.plan_shown)

    def test_what_they_added_was_built(self):
        self.assertEqual(self.status(), AWAITING, self.out)
        self.assertIn('"de"', self.main_file("registry.py"))
        self.assertIn("hallo", self.main_file("de.py"))

    def test_no_agent_can_drop_that_check_afterwards(self):
        self.assertEqual(len(self.kept), 2)
        for refusal in self.kept:
            self.assertIn("comes from the person's own words", refusal)
        s = self.store()
        theirs = [c for t in s._active_tasks("R-1") for c in s.checks(t["id"]) if c["from_person"]]
        self.assertEqual([(c["status"], c["quote"]) for c in theirs], [("active", LATE)])

    def test_a_quote_the_person_never_said_makes_no_plan(self):
        fresh = self.store()
        rid = fresh.act("human", "human", "submit_requirement", text=REQ)["requirement_id"]
        fresh.act("agy", "planner", "reply", requirement_id=rid, kind="settled", reading="r")
        scan(fresh, rid)
        part = {**lang_part("fr"), "checks_from_person": [{"text": "德语也要。", "quote": "德语必须有"}]}
        with self.assertRaises(RuleError) as caught:
            fresh.act("agy", "planner", "create_plan", requirement_id=rid, summary="s", tasks=[part])
        self.assertIn("the quote is not copied exactly", str(caught.exception))
        self.assertEqual(fresh._active_tasks(rid), [])


class Disagrees(Flow):
    SHARED = True

    def build(self):
        self.submit(FH_CASE="disagree")
        self.first = self.run_to(3)  # nothing to ask: settled at once, and planned
        self.first_plan = [t["id"] for t in self.store()._active_tasks("R-1")]
        self.first_summary = self.store().requirement("R-1")["summary"]
        self.said = self.ok("say", "R-1", OBJECTION)
        self.after_say = self.status()
        self.second = self.run_to(3)
        self.after_second = self.status()
        self.ok("approve", "R-1")
        self.out = self.run_to(3)

    def test_the_planner_did_not_ask_for_the_sake_of_asking(self):
        self.assertEqual([t for t in self.talk() if t[0] == "planner"], [])
        self.assertEqual(self.first_plan, ["T-1"])
        self.assertNotIn("德语", self.first_summary)

    def test_saying_so_voids_the_plan_shown_and_keeps_it(self):
        s = self.store()
        self.assertEqual(self.after_say, "draft")
        self.assertEqual(s.task("T-1")["status"], "void")
        self.assertIn("the plan that was shown is set aside", self.said)
        self.assertEqual(self.talk(), [("person", "say", OBJECTION)])

    def test_the_planner_plans_again_with_what_they_said(self):
        s = self.store()
        self.assertEqual(self.after_second, "awaiting_approval")
        self.assertEqual([t["title"] for t in s._active_tasks("R-1") if t["kind"] == "dev"], ["加上法语", "加上德语"])
        self.assertIn("和上一版不同", s.requirement("R-1")["summary"])
        self.assertEqual(len(s.readings("R-1")), 2)
        self.assertIn(OBJECTION, s.reading("R-1"))
        theirs = [c["quote"] for t in s._active_tasks("R-1") for c in s.checks(t["id"]) if c["from_person"]]
        self.assertEqual(theirs, [OBJECTION])

    def test_the_person_approves_the_changed_plan_and_gets_it(self):
        self.assertEqual(self.status(), AWAITING, self.out)
        self.assertEqual(len(self.events("approve_plan", ok=True)), 1)
        self.assertIn("hallo", self.main_file("de.py"))
        self.assertEqual(self.refused(), [])

    def test_it_took_no_replan_and_nothing_was_added_at_approval(self):
        self.assertEqual(self.events("replan"), [])
        self.assertEqual(json.loads(self.events("approve_plan", ok=True)[0]["detail"])["args"], {})
        self.assertEqual(self.store().plan_changes("R-1"), [])  # nothing approved was changed: nothing to report

    def test_the_rounds_after_the_objection_went_on_from_the_same_session(self):
        before = [s for s in self.planner_sessions() if s["purpose"] in ("converse", "plan")]
        self.assertEqual([(s["purpose"], bool(s["resumed"])) for s in before],
                         [("converse", False), ("plan", True), ("converse", True), ("plan", True)])

    def test_the_page_shows_the_old_plan_as_set_aside(self):
        items = timeline.conversation(self.store(), "R-1")
        plans = [i for i in items if i["kind"] == "plan"]
        self.assertEqual([p["voided"] for p in plans], [True, False])
        said = next(i for i in items if i["kind"] == "say")
        self.assertEqual((said["who"], said["text"], said["objects"]), ("human", OBJECTION, True))
        self.assertLess(plans[0]["order"], said["order"])
        self.assertLess(said["order"], plans[1]["order"])


class CannotLoad(Flow):
    """Decision 1: the store is the truth. The planner's session of the round before is gone (its harness's own
    files were cleaned up), so the next round is a new session, which reads everything that was said."""

    def forget_sessions(self) -> list[str]:
        gone = glob.glob(os.path.join(self.home, "fake-sessions", "*.json"))
        for path in gone:
            os.remove(path)
        return gone

    def two_rounds(self) -> None:
        self.submit(FH_CASE="load")
        self.run_to(3)
        self.ok("say", "R-1", A1)

    def test_a_session_that_cannot_be_loaded_falls_back_to_a_new_one_that_reads_the_conversation(self):
        self.two_rounds()
        self.assertEqual(len(self.forget_sessions()), 1)
        out = self.run_to(3)
        first, second = self.planner_sessions()
        self.assertFalse(second["resumed"])
        self.assertNotEqual(first["harness_session"], second["harness_session"])
        self.assertIn("could not load the earlier session", second["error"])
        self.assertTrue(second["ok"], out)
        # It remembers nothing, read both turns from the store, and asked the next question, not the first again.
        seen = self.seen("converse")[-1]
        self.assertEqual((seen["resumed"], seen["remembered"], seen["read"]), (False, 0, 2))
        self.assertEqual(self.talk()[-1], ("planner", "ask", Q2))
        # The round after that loads the new session.
        self.ok("say", "R-1", A2)
        self.run_to(3)
        self.assertEqual([bool(s["resumed"]) for s in self.planner_sessions()], [False, False, True, True])
        self.assertEqual(self.status(), "awaiting_approval")
        self.ok("approve", "R-1")
        self.run_to(3)
        self.assertEqual(self.status(), AWAITING)

    def test_loading_can_be_turned_off(self):
        self.ok("config", "resume", "off")
        self.two_rounds()
        self.run_to(3)
        self.assertEqual([bool(s["resumed"]) for s in self.planner_sessions()], [False, False])
        self.assertEqual(self.talk()[-1], ("planner", "ask", Q2))

    def test_another_harness_for_the_planner_starts_anew(self):
        self.two_rounds()
        self.ok("config", "harness.planner", M + "planner_again")
        self.run_to(3)
        self.assertEqual([bool(s["resumed"]) for s in self.planner_sessions()], [False, False])
        self.assertEqual(self.talk()[-1], ("planner", "ask", Q2))

    def test_a_session_that_failed_is_not_gone_on_from(self):
        self.two_rounds()
        s = self.store()
        s.db.execute("UPDATE sessions SET ok = 0 WHERE requirement_id = 'R-1'")
        self.run_to(3)
        self.assertEqual([bool(x["resumed"]) for x in self.planner_sessions()], [False, False])

    def test_a_harness_that_cannot_load_a_session_is_never_asked_to(self):
        self.assertNotIn("dsh", adapters.RESUMABLE)
        self.assertNotIn("codex", adapters.RESUMABLE)
        self.assertEqual(set(prompts.AGAIN), {"converse", "plan"})


def planner_again(agent) -> str:
    return planner(agent)


planner_again.converses = True


class WithoutAConversation(Flow):
    """A scripted planner that knows nothing of the conversation: the fake settles for it, so every flow written
    before this stage runs as it did, with one session more in front."""
    AGENTS = M

    def init(self, **harness):
        super().init(**harness)
        self.ok("config", "harness.planner", M + "settles_at_once")

    def test_it_is_settled_at_once_and_planned(self):
        self.submit(FH_CASE="none")
        self.run_to(3)
        self.assertEqual(self.status(), "awaiting_approval")
        self.assertEqual([s["purpose"] for s in self.planner_sessions()], ["converse", "plan"])
        self.assertEqual(self.store().reading("R-1"), REQ)
        self.assertEqual(self.talk(), [])


# --- a store made before this stage -----------------------------------------------------------------

def strip_stage3(path: str) -> None:
    """Make the store at `path` what it would be had it been made before this stage: no table and no column of
    the conversation. The requirement's rows stay as they are."""
    db = sqlite3.connect(path)
    db.execute("DROP TABLE turns")
    db.execute("DROP TABLE readings")
    db.execute("DROP TABLE scans")  # stage 4's, which a store that old does not have either
    for table, column in (("requirements", "settled"), ("requirements", "start_now"), ("requirements", "read_turn"),
                          ("sessions", "resumed")):
        db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db.commit()
    db.close()


class OldStore(Flow):
    def columns(self, table: str) -> set[str]:
        db = sqlite3.connect(os.path.join(self.home, "freehands.db"))
        try:
            return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        finally:
            db.close()

    def waiting_for_approval(self) -> None:
        self.submit(FH_CASE="none")
        self.run_to(3)
        self.assertEqual(self.status(), "awaiting_approval")
        strip_stage3(os.path.join(self.home, "freehands.db"))
        self.assertNotIn("settled", self.columns("requirements"))

    def test_a_requirement_that_was_waiting_for_approval_is_approved_and_delivered(self):
        self.waiting_for_approval()
        self.assertIn("T-1", self.ok("plan", "R-1"))  # opening it adds what is missing
        self.assertIn("settled", self.columns("requirements"))
        self.assertEqual(self.store().turns("R-1"), [])
        self.ok("approve", "R-1")
        out = self.run_to(3)
        self.assertEqual(self.status(), AWAITING, out)
        self.assertIn('"fr"', self.main_file("registry.py"))

    def test_the_person_can_speak_instead_and_the_planner_plans_again(self):
        self.waiting_for_approval()
        self.ok("say", "R-1", OBJECTION)
        self.assertEqual(self.store().task("T-1")["status"], "void")
        self.run_to(3)
        self.assertEqual(self.status(), "awaiting_approval")
        self.assertEqual(len([t for t in self.store()._active_tasks("R-1")]), 2)
        self.ok("approve", "R-1")
        self.run_to(3)
        self.assertEqual(self.status(), AWAITING)

    def test_a_plan_sent_back_the_old_way_is_planned_again_and_its_reason_can_be_quoted(self):
        self.submit(FH_CASE="none")
        self.run_to(3)
        path = os.path.join(self.home, "freehands.db")
        db = sqlite3.connect(path)  # what `replan` used to leave: the reason as a note, the plan void, a draft
        db.execute("INSERT INTO notes (id, requirement_id, kind, text, ts) VALUES ('N-1', 'R-1', 'replan', ?, 5.0)",
                   ("德语也要一起加上",))
        db.execute("UPDATE tasks SET status = 'void'")
        db.execute("UPDATE requirements SET status = 'draft'")
        db.commit()
        db.close()
        strip_stage3(path)
        s = self.store()
        view = s.act("agy", "planner", "get_requirement", requirement_id="R-1")
        self.assertEqual(view["human_notes"], [{"id": "N-1", "kind": "replan", "text": "德语也要一起加上"}])
        self.assertEqual(s._check_quote("R-1", "德语也要一起加上"), "德语也要一起加上")
        self.run_to(3)
        self.assertEqual(self.status(), "awaiting_approval")
        self.assertEqual([p["purpose"] for p in self.planner_sessions()][-2:], ["converse", "plan"])
        # The page shows the plan they sent back then as set aside, and the new one.
        plans = [i["voided"] for i in timeline.conversation(self.store(), "R-1") if i["kind"] == "plan"]
        self.assertEqual(plans, [True, False])

    def test_an_old_question_of_the_planners_before_the_plan_is_still_answered(self):
        self.submit(FH_CASE="none")
        s = self.store()
        s.db.execute("INSERT INTO decisions (id, requirement_id, question, options, effects, status, raised_by, "
                     "raised_at, role) VALUES ('Q-1', 'R-1', '用哪种？', ?, ?, 'open', 'agy', 1.0, 'planner')",
                     (json.dumps(["甲", "乙", "终止这个需求"]), json.dumps(["resume", "resume", "abort"])))
        strip_stage3(os.path.join(self.home, "freehands.db"))
        self.run_to(3)  # the question waits, as it did
        self.assertEqual(self.planner_sessions(), [])
        self.ok("answer", "Q-1", "1", "--note", "乙，而且要快")
        self.run_to(3)
        self.assertEqual(self.status(), "awaiting_approval")
        said = self.store().conversation("R-1")
        self.assertEqual([(e["who"], e["kind"]) for e in said], [("planner", "question"), ("person", "answer")])
        self.assertEqual(self.store()._check_quote("R-1", "而且要快"), "而且要快")


# --- the store's rules ---------------------------------------------------------------------------

class Talk(StoreCase):
    def submit(self, text: str = "做一个分页函数。", settled: bool = False) -> str:
        return super().submit(text, settled)  # as the person submitted it: nothing said, nothing settled

    def ask(self, rid: str, text: str = Q1) -> dict:
        return self.do("planner", "reply", requirement_id=rid, kind="ask", text=text)

    def settle(self, rid: str, reading: str = "what they want") -> dict:
        """The planner says the direction is settled; the reviewer's scan that follows (design 5.14) is in."""
        said = self.do("planner", "reply", requirement_id=rid, kind="settled", reading=reading)
        scan(self.s, rid)
        return said

    def say(self, rid: str, text: str = A1) -> dict:
        return self.do("human", "say", requirement_id=rid, text=text)

    def read(self, rid: str) -> dict:
        return self.do("planner", "get_requirement", requirement_id=rid)

    def status(self, rid: str) -> str:
        return self.s.requirement(rid)["status"]

    def test_asking_makes_the_requirement_wait_for_the_person(self):
        rid = self.submit()
        self.assertEqual(self.ask(rid)["status"], TALKING)
        self.assertEqual(self.status(rid), TALKING)
        self.assertIn("you asked already", self.refused("planner", "reply", requirement_id=rid, kind="ask", text="?"))
        self.assertIn("you asked the person", self.refused(
            "planner", "create_plan", requirement_id=rid, summary="s", tasks=[]))
        self.assertEqual(self.say(rid)["status"], "draft")
        self.assertEqual(self.status(rid), "draft")

    def test_only_the_person_says_a_turn_and_only_the_planner_replies(self):
        rid = self.submit()
        for role in ("planner", "implementer", "reviewer", "system"):
            self.assertIn("may not say", self.refused(role, "say", requirement_id=rid, text="x"))
            self.assertIn("may not start", self.refused(role, "start", requirement_id=rid))
        for role in ("human", "implementer", "reviewer", "system"):
            self.assertIn("may not reply", self.refused(role, "reply", requirement_id=rid, kind="ask", text="x"))

    def test_a_turn_is_stored_exactly_as_typed(self):
        rid = self.submit()
        words = "  页码从 1 开始。\n\n  还有：`size` 不能是 0 \t"
        self.say(rid, words)
        self.assertEqual(self.s.turns(rid)[0]["text"], words)
        self.assertIn("say something", self.refused("human", "say", requirement_id=rid, text="  \n"))

    def test_no_action_changes_or_removes_a_turn(self):
        rid = self.submit()
        self.say(rid, "原话")
        self.ask_after_reading(rid)
        self.say(rid, "第二句")
        writes = [name for name in dir(Store) if name.startswith("_")]
        source = open(store_module.__file__, encoding="utf-8").read()
        self.assertNotIn("UPDATE turns", source)
        self.assertNotIn("DELETE FROM turns", source)
        self.assertEqual([t["text"] for t in self.s.turns(rid) if t["who"] == "person"], ["原话", "第二句"])
        self.assertTrue(writes)

    def ask_after_reading(self, rid: str) -> None:
        self.read(rid)
        self.ask(rid)

    def test_the_planner_must_read_what_the_person_said_before_it_goes_on(self):
        rid = self.submit()
        self.read(rid)
        self.say(rid, "还有一句")  # said while the planner's session is under way
        for kind, extra in (("ask", {"text": "?"}), ("settled", {"reading": "r"})):
            self.assertIn("the person said something since you last read",
                          self.refused("planner", "reply", requirement_id=rid, kind=kind, **extra))
        self.read(rid)
        self.settle(rid)
        self.say(rid, "再补一句")
        self.assertIn("the person said something since you last read", self.refused(
            "planner", "create_task", requirement_id=rid, title="t", spec="s", files=["a.py"], checks=CHECKS))
        # Reading the conversation page by page counts once the last page is read.
        self.assertIsNone(self.do("planner", "get_conversation", requirement_id=rid)["more_after"])
        self.settle(rid)
        self.plan(rid)

    def test_a_plan_needs_a_settled_direction(self):
        rid = self.submit()
        refusal = self.refused("planner", "create_task", requirement_id=rid, title="t", spec="s", files=["a.py"],
                               checks=CHECKS)
        self.assertIn("say first that the direction is settled", refusal)
        self.assertIn("ask it with reply", refusal)
        self.assertIn("say first that the direction is settled", self.refused(
            "planner", "create_plan", requirement_id=rid, summary="s", tasks=[]))
        self.assertIn("write `reading`", self.refused("planner", "reply", requirement_id=rid, kind="settled"))
        self.assertEqual(self.settle(rid, "分页函数")["direction_settled"], True)
        self.assertEqual(self.s.reading(rid), "分页函数")
        self.plan(rid)
        self.assertEqual(self.status(rid), "awaiting_approval")

    def test_what_the_person_says_unsettles_the_direction(self):
        rid = self.submit()
        self.settle(rid)
        self.say(rid, "等一下，还要支持倒序")
        self.read(rid)
        self.assertIn("say first that the direction is settled", self.refused(
            "planner", "create_plan", requirement_id=rid, summary="s", tasks=[]))
        self.settle(rid, "分页，还要倒序")
        self.assertEqual([r["text"] for r in self.s.readings(rid)], ["what they want", "分页，还要倒序"])

    def test_start_refuses_every_question_until_the_plan_is_made(self):
        rid = self.submit()
        self.ask(rid)
        self.assertEqual(self.do("human", "start", requirement_id=rid)["status"], "draft")
        self.assertIn("ask nothing more before the plan", self.refused(
            "planner", "reply", requirement_id=rid, kind="ask", text="还有一个问题"))
        self.assertIn("the person said to start", self.refused(
            "planner", "escalate", requirement_id=rid, question="还有一个问题", options=["a", "b"]))
        refusal = self.refused("planner", "create_plan", requirement_id=rid, summary="s", tasks=[])
        self.assertIn("put every assumption you make into the reading", refusal)
        self.assertIn("you said \"start\" on", self.refused("human", "start", requirement_id=rid))
        self.settle(rid)
        self.plan(rid)
        self.assertIn("approve it, or say what should change", self.refused("human", "start", requirement_id=rid))
        self.do("human", "approve_plan", requirement_id=rid)
        self.assertEqual(self.status(rid), "approved")

    def test_after_the_person_objects_the_planner_may_ask_again(self):
        rid = self.submit()
        self.do("human", "start", requirement_id=rid)
        self.settle(rid)
        tid = self.plan(rid)
        said = self.say(rid, "不对，我要的是游标分页")
        self.assertEqual(said["voided"], [tid])
        self.assertEqual(self.s.task(tid)["status"], "void")
        self.assertFalse(self.s.requirement(rid)["start_now"])
        self.read(rid)
        self.ask(rid, "游标用什么字段？")  # their words reopened the conversation; "start" was about the old plan
        self.assertEqual(self.status(rid), TALKING)

    def test_before_approval_the_planner_asks_in_the_conversation_only(self):
        rid = self.submit()
        self.assertIn("ask with reply", self.refused(
            "planner", "escalate", requirement_id=rid, question="哪种？", options=["a", "b"]))
        self.settle(rid)
        self.plan(rid)
        self.assertIn("ask with reply", self.refused(
            "planner", "escalate", requirement_id=rid, question="哪种？", options=["a", "b"]))
        # The system still asks about its own failures, whatever the requirement is doing.
        self.do("system", "escalate", requirement_id=rid, question="git 出了问题", options=["重试"])

    def test_between_approval_and_delivery_the_person_speaks_only_when_asked(self):
        rid = self.submit()
        self.settle(rid)
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.assertIn("the work is under way", self.refused("human", "say", requirement_id=rid, text="再加一条"))
        self.assertIn("is said before the plan is made", self.refused("human", "start", requirement_id=rid))
        self.assertIn("only before the plan is made", self.refused(
            "planner", "reply", requirement_id=rid, kind="ask", text="?"))
        # Asked, they answer as stages 1 and 2 made it, and the answer is theirs to quote.
        self.do("system", "start_work", task_id=tid)
        self.do("planner", "escalate", task_id=tid, question="页码 0 算不算合法？", options=["算", "不算"])
        did = self.s.open_decision(rid)["id"]
        self.do("human", "answer_decision", decision_id=did, choice=1, note="不算，直接报错")
        self.assertEqual(self.s._check_quote(rid, "直接报错"), "直接报错")

    def test_once_delivered_the_person_sends_it_back_rather_than_says_a_turn(self):
        rid = self.submit()
        self.s.db.execute("UPDATE requirements SET status = ? WHERE id = ?", (AWAITING, rid))
        self.assertIn("send it back", self.refused("human", "say", requirement_id=rid, text="不对"))
        self.s.db.execute("UPDATE requirements SET status = 'delivered' WHERE id = ?", (rid,))
        self.assertIn("is finished", self.refused("human", "say", requirement_id=rid, text="不对"))

    def test_a_question_of_the_systems_is_answered_before_the_person_speaks(self):
        rid = self.submit()
        self.do("system", "escalate", requirement_id=rid, question="卡住了", options=["再试"])
        self.assertIn("waits for your answer", self.refused("human", "say", requirement_id=rid, text="x"))
        self.assertIn("waits for your answer", self.refused("human", "start", requirement_id=rid))
        self.assertIn("still open", self.refused("planner", "reply", requirement_id=rid, kind="ask", text="?"))

    def test_the_planners_quote_rule_covers_every_turn_of_the_persons(self):
        rid = self.submit()
        self.ask(rid, "要不要支持倒序？这是规划者的话")
        self.say(rid, "要支持倒序，默认每页 20 条")
        self.read(rid)
        self.assertEqual(self.s._check_quote(rid, "默认每页 20 条"), "默认每页 20 条")
        with self.assertRaises(RuleError):
            self.s._check_quote(rid, "这是规划者的话")  # the planner's own turn is not the person's words
        self.settle(rid)
        made = self.do("planner", "create_plan", requirement_id=rid, summary="s", tasks=[{
            "name": "a", "title": "分页", "spec": "s", "checks": ["页码从 1 开始。"],
            "checks_from_person": [{"text": "默认每页 20 条。", "quote": "默认每页 20 条"}],
            "depends_on": [], "review_first": False}])
        tid = made["parts"]["a"]
        self.assertEqual([(c["source"], c["from_person"], c["quote"]) for c in self.s.checks(tid)],
                         [("planner", 0, None), ("planner", 1, "默认每页 20 条")])

    def test_a_later_turn_can_replace_an_earlier_check_of_theirs_and_nothing_else_can(self):
        rid = self.submit()
        self.say(rid, "默认每页 20 条")
        self.read(rid)
        self.settle(rid)
        made = self.do("planner", "create_plan", requirement_id=rid, summary="s", tasks=[{
            "name": "a", "title": "分页", "spec": "s", "checks": ["页码从 1 开始。", "非法参数报错。"],
            "checks_from_person": [{"text": "默认每页 20 条。", "quote": "默认每页 20 条"}],
            "depends_on": [], "review_first": False}])
        tid = made["parts"]["a"]
        theirs = next(c for c in self.s.checks(tid) if c["from_person"])
        self.do("human", "approve_plan", requirement_id=rid)
        self.assertIn("comes from the person's own words", self.refused(
            "planner", "set_check", requirement_id=rid, op="replace", check_id=theirs["id"], text="默认每页 50 条。",
            quote="默认每页 20 条", reason="r"))  # their earlier words do not replace their own check

    def test_get_requirement_ends_with_the_conversation_and_its_newest_turn(self):
        rid = self.submit()
        self.ask(rid)
        self.say(rid, A1)
        view = self.read(rid)
        self.assertEqual(list(view)[-1], "conversation")
        talk = view["conversation"]
        self.assertEqual(list(talk)[-1], "turns")
        self.assertEqual(talk["turns"][-1], {"i": 2, "who": "person", "kind": "say", "text": A1})
        self.assertEqual((talk["person_said_start"], talk["direction_settled"], talk["waits_for"]),
                         (False, False, "the planner"))
        # The planner's reading is its own: nobody else is handed it through this view.
        self.settle(rid, "我的理解")
        self.assertEqual(self.read(rid)["conversation"]["your_reading"], "我的理解")
        self.assertNotIn("your_reading", self.do("reviewer", "get_requirement", requirement_id=rid)["conversation"])

    def test_a_long_conversation_is_read_in_pages(self):
        rid = self.submit()
        long = "很长的一段话。" * 500  # 3500 characters a turn
        for i in range(4):
            self.say(rid, f"{i}：{long}")
        first = self.do("planner", "get_conversation", requirement_id=rid)
        self.assertEqual((len(first["turns"]), first["more_after"], first["of"]), (2, 2, 4))
        self.assertIn("the person said something since you last read", self.refused(
            "planner", "reply", requirement_id=rid, kind="settled", reading="r"))  # not read to the end yet
        rest = self.do("planner", "get_conversation", requirement_id=rid, after=first["more_after"])
        self.assertEqual(([t["i"] for t in rest["turns"]], rest["more_after"]), ([3, 4], None))
        self.settle(rid)

    def test_one_conversation_holds_the_talk_before_the_plan_and_the_questions_after(self):
        rid = self.submit()
        self.ask(rid)
        self.say(rid, A1)
        self.read(rid)
        self.settle(rid)
        tid = self.plan(rid)
        self.do("human", "approve_plan", requirement_id=rid)
        self.do("system", "start_work", task_id=tid)
        self.do("planner", "escalate", task_id=tid, question="页码 0 算不算合法？", options=["算", "不算"])
        self.do("human", "answer_decision", decision_id=self.s.open_decision(rid)["id"], choice=1, note="直接报错")
        said = self.s.conversation(rid)
        self.assertEqual([(e["i"], e["who"], e["kind"]) for e in said],
                         [(1, "planner", "ask"), (2, "person", "say"), (3, "planner", "question"),
                          (4, "person", "answer")])
        self.assertEqual((said[3]["choice"], said[3]["text"]), ("不算", "直接报错"))
        self.assertEqual(said[2]["options"], ["算", "不算", "终止这个需求"])
        view = self.do("planner", "get_requirement", requirement_id=rid)
        self.assertEqual([t["kind"] for t in view["conversation"]["turns"]], ["ask", "say", "question", "answer"])

    def test_a_turn_said_moves_the_requirement_for_the_stall_count(self):
        rid = self.submit()
        before = self.s.fingerprint(rid)
        self.settle(rid)
        settled = self.s.fingerprint(rid)
        self.assertNotEqual(before, settled)
        self.say(rid)
        self.assertNotEqual(settled, self.s.fingerprint(rid))

    def test_the_person_can_stop_the_requirement_while_it_waits_for_them(self):
        rid = self.submit()
        self.ask(rid)
        self.do("system", "escalate", requirement_id=rid, question="卡住了", options=["再试"])
        did = self.s.open_decision(rid)["id"]
        self.do("human", "answer_decision", decision_id=did, choice=1)
        self.assertEqual(self.status(rid), "aborted")
        self.assertIn("is finished", self.refused("human", "say", requirement_id=rid, text="x"))


class Removed(StoreCase):
    def test_replan_is_no_action_of_the_store(self):
        rid = self.submit()
        self.assertNotIn("replan", store_module.ALLOWED)
        self.assertIn("may not replan", self.refused("human", "replan", requirement_id=rid, note="重做"))
        self.assertFalse(hasattr(Store, "_replan"))

    def test_approve_plan_takes_no_extras(self):
        rid = self.submit()
        self.plan(rid)
        for extra in ({"add": ["再加一条"]}, {"drop": ["C-1"]}, {"edit": {"C-1": "改"}}, {"add_to": {"T-1": ["x"]}}):
            self.assertTrue(self.refused("human", "approve_plan", requirement_id=rid, **extra)
                            .startswith("bad arguments"))
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")
        self.assertEqual(self.do("human", "approve_plan", requirement_id=rid),
                         {"requirement_id": rid, "status": "approved"})
        self.assertEqual([c["source"] for c in self.s.checks("T-1")], ["planner", "planner"])

    def test_what_they_wanted_to_add_goes_through_the_conversation(self):
        rid = self.submit()
        self.plan(rid)
        self.do("human", "say", requirement_id=rid, text="每页最多 100 条")
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        self.assertEqual(self.s._active_tasks(rid), [])
        self.do("planner", "get_requirement", requirement_id=rid)
        self.assertEqual(self.s._check_quote(rid, "每页最多 100 条"), "每页最多 100 条")


class CommandLine(Flow):
    def test_the_removed_commands_and_options_are_gone(self):
        self.submit(FH_CASE="none")
        self.run_to(3)
        for argv in (("replan", "R-1", "--note", "重做"), ("approve", "R-1", "--add", "再加一条"),
                     ("approve", "R-1", "--drop", "C-1"), ("approve", "R-1", "--edit", "C-1", "改")):
            with self.assertRaises(SystemExit) as caught:  # argparse does not know them
                self.cli(*argv)
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.status(), "awaiting_approval")
        self.ok("approve", "R-1")

    def test_say_takes_the_words_from_a_file_too(self):
        self.submit(FH_CASE="twice")
        self.run_to(3)
        path = os.path.join(self.tmp, "answer.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("法语。\n\n还有一行。\n")
        self.ok("say", "R-1", "--file", path)
        self.assertEqual(self.talk()[-1], ("person", "say", "法语。\n\n还有一行。\n"))
        code, out = self.cli("say", "R-1", "x", "--file", path)
        self.assertEqual(code, 2, out)

    def test_a_refused_turn_says_why(self):
        self.submit(FH_CASE="none")
        self.run_to(3)
        self.ok("approve", "R-1")
        code, out = self.cli("say", "R-1", "再加一条")
        self.assertEqual(code, 2)
        self.assertIn("refused: the plan of R-1 is approved and the work is under way", out)

    def test_status_says_whose_turn_it_is(self):
        self.submit(FH_CASE="twice")
        self.run_to(3)
        self.assertIn("the planner asked you something: freehands talk R-1", self.ok("status"))
        self.assertIn("your turn: freehands say R-1 TEXT, or freehands start R-1", self.ok("talk", "R-1"))


class Words(unittest.TestCase):
    def test_before_the_plan_the_planner_has_reply_and_no_escalate(self):
        self.assertEqual(tools.tools_for("planner", "converse"),
                         ["get_requirement", "get_conversation", "get_scan", "reply"])
        shown = tools.tools_for("planner", "plan")
        for name in ("get_requirement", "create_plan", "reply", "request_research"):
            self.assertIn(name, shown)
        for purpose in ("converse", "plan"):
            self.assertNotIn("escalate", tools.tools_for("planner", purpose))
            self.assertNotIn("escalate", prompts.BY_PURPOSE[purpose])
        for purpose in ("ruling", "report", "intake"):  # asking during the work stays as it was
            self.assertIn("escalate", tools.tools_for("planner", purpose))
            self.assertNotIn("reply", tools.tools_for("planner", purpose))

    def test_nobody_else_is_shown_the_conversations_tools(self):
        for (role, purpose), names in tools.BY_PURPOSE.items():
            if role != "planner":
                self.assertNotIn("reply", names)
                self.assertNotIn("get_conversation", names)

    def test_the_prompts_say_what_the_person_settled(self):
        self.assertIn("put everything you need to ask into this one turn", prompts.CONVERSE)
        self.assertIn("Not every detail has to be", prompts.CONVERSE)
        self.assertIn("do not ask for the sake of asking", prompts.CONVERSE)
        self.assertIn("person_said_start", prompts.CONVERSE)
        self.assertIn("person_said_start", prompts.PLAN)
        self.assertIn("every assumption you made in their place", prompts.PLAN)
        self.assertIn("checks_from_person", prompts.PLAN)
        self.assertIn("their turns in `conversation`", prompts.BASE)
        self.assertNotIn("replan", prompts.PLAN)

    def test_a_loaded_session_is_told_only_that_it_is_its_turn_again(self):
        for purpose, text in prompts.AGAIN.items():
            self.assertLess(len(text), len(prompts.BY_PURPOSE[purpose]) / 3)
            self.assertIn("get_requirement", text)
        self.assertIn("reply", prompts.CONVERSE_AGAIN)
        self.assertIn("create_plan", prompts.PLAN_AGAIN)

    def test_the_tools_say_what_changed(self):
        self.assertIn("checks_from_person", json.dumps(tools.TOOLS["create_plan"]))
        self.assertIn("Refused until you said the direction is settled", tools.TOOLS["create_plan"]["description"])
        self.assertIn("once they approved the plan", tools.TOOLS["escalate"]["description"])
        self.assertEqual(tools.TOOLS["reply"]["inputSchema"]["properties"]["kind"]["enum"], ["ask", "settled"])

    def test_a_scenario_without_a_conversation_is_settled_by_the_fake(self):
        self.assertFalse(getattr(settles_at_once, "converses", False))
        self.assertTrue(planner.converses)
        self.assertTrue(callable(fake.settle_at_once))


if __name__ == "__main__":
    unittest.main()
