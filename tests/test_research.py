"""Direction 5 (design 5.11): research before the plan, when the person asks for it, with the fake harness and no
model.

    Off          a requirement submitted without --research: no research, get_requirement has none
    Found        the planner hands over with a focus; the researcher records references; the planner plans with them
    AskFirst     the planner asks its question first; research comes after the answer and sees it
    Failed       a researcher that does not finish, or is cut off at its time limit: the planner plans anyway,
                 with what was recorded
    Replan       a plan sent back is redone with the same references: research happens once
    Rules        the plan waits for the research; one per requirement; what a reference may say (https, licences
                 for code and libraries, at most five, bounded fields); who may do what; what a researcher reads;
                 a harness that cannot be held to web search

Run:  python3 -m unittest tests.test_research -v
"""

from __future__ import annotations

import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands.store import MAX_REFS, RuleError  # noqa: E402
from tests.test_flow import FlowCase  # noqa: E402
from tests.test_rules import settle  # noqa: E402

M = "fake:tests.test_research:"
SYS = ("scheduler", "system")
FOCUS = "人要网页版，重点找计时和跨日统计的做法。"
REF = {"url": "https://github.com/example/pomodoro", "name": "pomodoro", "what": "一个网页番茄钟。",
       "borrow": "code", "detail": "拷 js/timer.js 里按时间戳补算的那段。", "license": "MIT",
       "last_activity": "2026-10-01", "stars": 18}


def note(path_var: str, entry: dict) -> None:
    path = os.environ.get(path_var)
    if path:
        with open(path, "a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# --- scripted agents ----------------------------------------------------------------------------

def planner(agent) -> str:
    if agent.purpose != "plan":
        agent.call("get_task")
        agent.call("write_report", text="交付了。")
        return "reported"
    view = agent.call("get_requirement")
    research = view.get("research")
    note("FH_PLANNER_SAW", {"research": research})
    if research and research["status"] == "not_started":
        said = [t for t in view["conversation"]["turns"] if t["who"] == "person"]
        if os.environ.get("FH_ASK") and not said:  # design 5.13: it asks in the conversation, before the research
            agent.call("reply", kind="ask", text="网页版还是命令行？")
            return "asked"
        if not view["conversation"]["direction_settled"]:
            agent.call("reply", kind="settled", reading="做一个番茄钟，" + "；".join(t["text"] for t in said))
        agent.call("request_research", focus=FOCUS)
        return "handed over"
    names = ", ".join(r["name"] for r in (research or {}).get("references", []))
    agent.call("create_plan", summary="写一个计时器。" + (f"参考了 {names}。" if names else ""), tasks=[
        {"name": "timer", "title": "计时", "spec": "Write timer.py.", "files": ["timer.py"],
         "checks": ["timer.py exists.", "It counts down."], "depends_on": [], "review_first": False}])
    return "1"


def researcher(agent) -> str:
    view = agent.call("get_requirement")
    note("FH_RESEARCHER_SAW", {**view, "cwd": os.getcwd()})
    mode = os.environ.get("FH_RESEARCH", "refs")
    if mode == "crash":
        raise RuntimeError("the researcher fell over")
    if mode == "forbidden":  # as dsh's adapter reports a session that called a tool outside web search
        agent.call("add_reference", **REF)
        from freehands.adapters.dsh import FORBIDDEN
        sys.stderr.write(f"{FORBIDDEN}: bash\n")
        sys.stderr.flush()
        raise SystemExit(1)
    if mode == "slow":  # one reference, then nothing until FreeHands cuts it off
        agent.call("add_reference", **REF)
        time.sleep(30)
        return "too slow"
    if mode == "refs":
        agent.call("add_reference", **REF)
        agent.call("add_reference", **{**REF, "url": "https://github.com/example/gpl-timer", "name": "gpl-timer",
                                       "borrow": "edge_cases", "detail": "后台挂起很久后切回；跨午夜。",
                                       "license": "GPL-3.0", "stars": None})
    agent.call("finish_research", note="找到两个可以借鉴的。" if mode == "refs" else "没找到合适的。")
    return "done"


# --- flows --------------------------------------------------------------------------------------

class Flow(FlowCase):
    def init(self, **harness):
        super().init(planner=M + "planner", researcher=M + "researcher")
        os.environ["FH_PLANNER_SAW"] = os.path.join(self.tmp, "planner.jsonl")
        os.environ["FH_RESEARCHER_SAW"] = os.path.join(self.tmp, "researcher.jsonl")

    def ok(self, *argv) -> str:
        code, out = self.cli(*argv)
        self.assertEqual(code, 0, out)
        return out

    def seen(self, who: str) -> list[dict]:
        path = os.environ[f"FH_{who.upper()}_SAW"]
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f]


class Off(Flow):
    def test_no_research_unless_asked(self):
        self.ok("submit", "做一个计时器")
        self.assertEqual(self.run_fh()[0], 3)
        s = self.store()
        self.assertEqual(self.purposes(), ["converse", "plan"])
        self.assertEqual(s.requirement("R-1")["status"], "awaiting_approval")
        self.assertIsNone(s.research("R-1"))
        self.assertEqual(self.seen("planner"), [{"research": None}])


class Found(Flow):
    SHARED = True

    def build(self):
        out = self.ok("submit", "做一个番茄钟", "--research")
        self.assertIn("look for existing projects", out)
        self.code, self.out = self.run_fh()

    def test_the_planner_hands_over_then_plans_with_the_references(self):
        self.assertEqual(self.code, 3, self.out)
        self.assertEqual(self.purposes(), ["converse", "plan", "research", "plan"])
        s = self.store()
        self.assertEqual(s.requirement("R-1")["status"], "awaiting_approval")
        self.assertIn("参考了 pomodoro, gpl-timer", s.requirement("R-1")["summary"])

    def test_the_research_is_kept_with_its_focus_and_references(self):
        s = self.store()
        r = s.research("R-1")
        self.assertEqual((r["status"], r["focus"], r["note"]), ("done", FOCUS, "找到两个可以借鉴的。"))
        refs = s.references("R-1")
        self.assertEqual([(x["id"], x["borrow"], x["license"], x["stars"]) for x in refs],
                         [("RF-1", "code", "MIT", 18), ("RF-2", "edge_cases", "GPL-3.0", None)])

    def test_the_planner_saw_not_started_then_the_references(self):
        first, second = self.seen("planner")
        self.assertEqual(first["research"]["status"], "not_started")
        self.assertEqual(second["research"]["status"], "done")
        self.assertEqual([x["url"] for x in second["research"]["references"]],
                         [REF["url"], "https://github.com/example/gpl-timer"])

    def test_the_researcher_read_the_words_and_the_focus_only(self):
        (view,) = self.seen("researcher")
        view.pop("cwd")
        self.assertEqual(set(view), {"requirement", "human_answers", "person_said", "focus", "references"})
        self.assertEqual(view["requirement"], {"id": "R-1", "text": "做一个番茄钟"})
        self.assertEqual(view["focus"], FOCUS)

    def test_no_refused_actions(self):
        self.assertEqual([e["action"] for e in self.store().events() if not e["ok"]], [])

    def test_the_researcher_ran_in_an_empty_directory_outside_the_repository_removed_after(self):
        cwd = os.path.realpath(self.seen("researcher")[0]["cwd"])
        for inside in (self.repo, self.home):
            self.assertFalse(cwd.startswith(os.path.realpath(inside) + os.sep), (cwd, inside))
        self.assertFalse(os.path.exists(cwd))

    def test_the_work_log_shows_it(self):
        from freehands.web.timeline import conversation, timeline
        log = timeline(self.store(), "R-1")
        verbs = [i.get("verb", "") for i in log if i["kind"] == "say"]
        self.assertTrue(any(v.startswith("找到参考：pomodoro（拷代码）") for v in verbs), verbs)
        self.assertIn("调研结束，找到 2 条参考", verbs)
        self.assertIn("找可以借鉴的现成项目", [i.get("purpose") for i in log if i["kind"] == "session"])
        # the person's view: their words and the plan summary, nothing of the research itself
        self.assertEqual([i["kind"] for i in conversation(self.store(), "R-1")], ["requirement", "plan"])


class AskFirst(Flow):
    def test_research_comes_after_the_answer(self):
        os.environ["FH_ASK"] = "1"
        self.ok("submit", "做一个番茄钟", "--research")
        self.assertEqual(self.run_fh()[0], 3)
        s = self.store()
        self.assertEqual(self.purposes(), ["converse", "plan"])
        self.assertEqual(s.requirement("R-1")["status"], "talking")
        self.assertIsNone(s.research("R-1"))  # nothing searched before the question is answered
        self.ok("say", "R-1", "命令行")
        self.assertEqual(self.run_fh()[0], 3)
        # The person's answer is taken in by a turn of the planner's (the fake settles), then the research, the plan.
        self.assertEqual(self.purposes(), ["converse", "plan", "converse", "plan", "research", "plan"])
        (view,) = self.seen("researcher")
        self.assertEqual(view["person_said"], ["命令行"])
        self.assertEqual(view["human_answers"], [])  # an answer in the conversation is a turn, not a choice


class Failed(Flow):
    def test_a_researcher_that_does_not_finish_lets_the_plan_go_ahead(self):
        os.environ["FH_RESEARCH"] = "crash"
        self.ok("submit", "做一个番茄钟", "--research")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        s = self.store()
        self.assertEqual(s.research("R-1")["status"], "failed")
        self.assertEqual(self.purposes(), ["converse", "plan", "research", "plan"])
        self.assertEqual(s.requirement("R-1")["status"], "awaiting_approval")
        self.assertIn("planning goes on", out)

    def test_cut_off_at_its_time_limit_keeps_what_it_recorded(self):
        os.environ["FH_RESEARCH"] = "slow"
        self.ok("submit", "做一个番茄钟", "--research")
        self.ok("config", "research.timeout", "4")
        started = time.time()
        self.assertEqual(self.run_fh()[0], 3)
        self.assertLess(time.time() - started, 25)
        s = self.store()
        self.assertEqual(s.research("R-1")["status"], "failed")
        self.assertEqual([r["name"] for r in s.references("R-1")], ["pomodoro"])
        self.assertIn("pomodoro", s.requirement("R-1")["summary"])

    def test_a_session_that_reached_past_web_search_leaves_nothing_behind(self):
        os.environ["FH_RESEARCH"] = "forbidden"
        self.ok("submit", "做一个番茄钟", "--research")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        s = self.store()
        self.assertEqual(s.research("R-1")["status"], "failed")
        self.assertEqual(s.references("R-1"), [])  # recorded, then discarded
        self.assertEqual(self.purposes(), ["converse", "plan", "research", "plan"])
        self.assertIn("nothing from it", out)

    def test_nothing_found_is_a_result(self):
        os.environ["FH_RESEARCH"] = "none"
        self.ok("submit", "做一个番茄钟", "--research")
        self.assertEqual(self.run_fh()[0], 3)
        r = self.store().research("R-1")
        self.assertEqual((r["status"], r["note"]), ("done", "没找到合适的。"))


class Replan(Flow):
    def test_a_redone_plan_reuses_the_references(self):
        self.ok("submit", "做一个番茄钟", "--research")
        self.assertEqual(self.run_fh()[0], 3)
        self.ok("say", "R-1", "再简单一点")  # the person does not agree with the plan shown (design 5.13)
        self.assertEqual(self.run_fh()[0], 3)
        self.assertEqual(self.purposes(), ["converse", "plan", "research", "plan", "converse", "plan"])
        self.assertEqual(len(self.store().references("R-1")), 2)


class Rules(Flow):
    def researching(self):
        self.ok("submit", "做一个番茄钟", "--research")
        s = self.store()
        settle(s, "R-1")
        s.act("agy", "planner", "request_research", requirement_id="R-1", focus=FOCUS)
        return s

    def add(self, s, **kw):
        return s.act("dsh", "researcher", "add_reference", requirement_id="R-1", **{**REF, **kw})

    def test_the_plan_waits_for_the_research(self):
        self.ok("submit", "做一个番茄钟", "--research")
        s = self.store()
        settle(s, "R-1")
        plan = dict(summary="x", tasks=[{"name": "a", "title": "a", "spec": "a", "files": ["a.py"],
                                         "checks": ["a", "b"]}])
        with self.assertRaisesRegex(RuleError, "call request_research"):
            s.act("agy", "planner", "create_plan", requirement_id="R-1", **plan)
        s.act("agy", "planner", "request_research", requirement_id="R-1")
        with self.assertRaisesRegex(RuleError, "under way"):
            s.act("agy", "planner", "create_plan", requirement_id="R-1", **plan)
        with self.assertRaisesRegex(RuleError, "one per requirement"):
            s.act("agy", "planner", "request_research", requirement_id="R-1")

    def test_no_research_the_person_did_not_ask_for(self):
        self.ok("submit", "做一个番茄钟")
        with self.assertRaisesRegex(RuleError, "did not ask"):
            self.store().act("agy", "planner", "request_research", requirement_id="R-1")

    def test_focus_is_one_sentence(self):
        self.ok("submit", "做一个番茄钟", "--research")
        settle(self.store(), "R-1")
        with self.assertRaisesRegex(RuleError, "one sentence"):
            self.store().act("agy", "planner", "request_research", requirement_id="R-1", focus="长" * 301)

    def test_what_a_reference_may_say(self):
        s = self.researching()
        with self.assertRaisesRegex(RuleError, "https link"):
            self.add(s, url="http://github.com/example/pomodoro")
        with self.assertRaisesRegex(RuleError, "permissive"):
            self.add(s, license="GPL-3.0")
        with self.assertRaisesRegex(RuleError, "permissive"):
            self.add(s, borrow="library", license="unknown")
        with self.assertRaisesRegex(RuleError, "`borrow` must be one of"):
            self.add(s, borrow="everything")
        with self.assertRaisesRegex(RuleError, "`detail` is longer than 800"):
            self.add(s, detail="长" * 801)
        with self.assertRaisesRegex(RuleError, "`name` is empty"):
            self.add(s, name=" ")
        self.add(s, license="Apache License 2.0")
        with self.assertRaisesRegex(RuleError, "recorded already"):
            self.add(s)
        self.add(s, url="https://github.com/example/gpl", borrow="edge_cases", license="GPL-3.0")
        for i in range(MAX_REFS - 2):
            self.add(s, url=f"https://github.com/example/p{i}", borrow="structure")
        with self.assertRaisesRegex(RuleError, f"at most {MAX_REFS}"):
            self.add(s, url="https://github.com/example/one-too-many")

    def test_nothing_after_finish_and_an_empty_finish_says_why(self):
        s = self.researching()
        with self.assertRaisesRegex(RuleError, "say in `note` why"):
            s.act("dsh", "researcher", "finish_research", requirement_id="R-1", note="")
        s.act("dsh", "researcher", "finish_research", requirement_id="R-1", note="没找到。")
        with self.assertRaisesRegex(RuleError, "research is over"):
            self.add(s)

    def test_licences_as_pages_write_them(self):
        from freehands.store import permissive
        for name in ("MIT License", "MIT licence", "Apache License, Version 2.0", "Apache Software License", "Apache 2",
                     "MIT OR Apache-2.0", "(MIT OR Apache-2.0)", "BSD Zero Clause License",
                     "Apache-2.0 WITH LLVM-exception", "The Unlicense", "MIT OR GPL-3.0"):
            self.assertTrue(permissive(name), name)
        for name in ("GPL-3.0", "LGPL-2.1", "MPL-2.0", "AGPL-3.0", "unknown", "", "MIT AND GPL-3.0",
                     "GPL-3.0 WITH Classpath-exception-2.0", "mit*", "NOASSERTION"):
            self.assertFalse(permissive(name), name)

    def test_stars_are_bounded(self):
        s = self.researching()
        with self.assertRaisesRegex(RuleError, "star count"):
            self.add(s, stars=10 ** 30)
        with self.assertRaisesRegex(RuleError, "star count"):
            self.add(s, stars=-1)
        self.assertEqual([e["action"] for e in s.events() if not e["ok"]], ["add_reference", "add_reference"])

    def test_only_the_planning_session_reads_the_references(self):
        s = self.researching()
        self.add(s)
        seen = {}
        for role, purpose in (("planner", "plan"), ("reviewer", "align"), ("planner", "settle"),
                              ("planner", "report")):
            token = s.act(*SYS, "begin_session", requirement_id="R-1", agent="x", role=role, purpose=purpose)["token"]
            seen[purpose] = "research" in s.act_session(token, "get_requirement")
        self.assertEqual(seen, {"plan": True, "align": False, "settle": False, "report": False})
        self.assertIn("research", s.act(*SYS, "get_requirement", requirement_id="R-1"))  # the scheduler, the page

    def test_who_may_do_what(self):
        s = self.researching()
        with self.assertRaisesRegex(RuleError, "may not add_reference"):
            s.act("agy", "planner", "add_reference", requirement_id="R-1", **REF)
        with self.assertRaisesRegex(RuleError, "may not create_plan"):
            s.act("dsh", "researcher", "create_plan", requirement_id="R-1", summary="x", tasks=[])
        with self.assertRaisesRegex(RuleError, "may not get_task"):
            s.act("dsh", "researcher", "get_task", requirement_id="R-1")

    def test_a_harness_that_cannot_be_held_to_web_search_is_not_started(self):
        self.ok("submit", "做一个番茄钟", "--research")
        self.ok("config", "harness.researcher", "codex")
        code, out = self.cli("run")  # codex is never started: the research ends before any session
        self.assertEqual(code, 3, out)
        self.assertEqual(self.purposes(), ["converse", "plan", "plan"])
        self.assertEqual(self.store().research("R-1")["status"], "failed")
        self.assertIn("cannot be held to web search", out)


class Tools(unittest.TestCase):
    def test_the_surfaces(self):
        from freehands.tools import TOOLS, tools_for
        self.assertEqual(tools_for("researcher", "research"), ["get_requirement", "add_reference", "finish_research"])
        self.assertIn("request_research", tools_for("planner", "plan"))
        for name in ("request_research", "add_reference", "finish_research"):
            self.assertIn(name, TOOLS)

    def test_dsh_switches_off_everything_but_the_web_for_a_researcher(self):
        from freehands.adapters import dsh
        entries = [("llm", "@deepseek-ai/dsh-llm"), ("tool-web", "@deepseek-ai/dsh-tool-web"),
                   ("tool-bash", "@deepseek-ai/dsh-tool-bash"), ("tool-fs", "@deepseek-ai/dsh-tool-fs"),
                   ("tool-new-exec", "@deepseek-ai/dsh-tool-new-exec"),  # a tool a later dsh adds
                   ("tool-goal", "@deepseek-ai/dsh-tool-goal"), ("tool-executor-native", "@deepseek-ai/dsh-x"),
                   ("mcp-github", "@deepseek-ai/dsh-mcp-client"),  # the person's own MCP server
                   ("browser", "some-vendor-browser"),  # a plugin not published by DeepSeek
                   ("agent-instructions", "@deepseek-ai/dsh-agent-instructions"),
                   ("web-fetch-http", "@deepseek-ai/dsh-web-fetch-http")]
        patch = dsh.research_patch(entries)
        off = {p["id"] for p in patch if p.get("disabled")}
        self.assertEqual(off, {"tool-bash", "tool-fs", "tool-new-exec", "mcp-github", "browser", "agent-instructions",
                               "web-fetch-http"})
        self.assertIn({"id": "web", "config": {"fetchProvider": "deepseek-fetch-api"}}, patch)

    def test_a_dsh_research_session_that_calls_another_tool_fails(self):
        from freehands.adapters import dsh
        final = {"type": "final", "text": "done", "reason": {"kind": "completed"}}
        ok = dsh.research_parse(0, [{"type": "tool_call", "tool": "web_fetch", "callId": "1"},
                                    {"type": "tool_call", "tool": "mcp__onto__finish_research", "callId": "2"},
                                    final], "", False)
        self.assertTrue(ok.ok, ok.error)
        bad = dsh.research_parse(0, [{"type": "tool_call", "tool": "bash", "callId": "1"}, final], "", False)
        self.assertFalse(bad.ok)
        self.assertIn(dsh.FORBIDDEN, bad.error)


if __name__ == "__main__":
    unittest.main()
