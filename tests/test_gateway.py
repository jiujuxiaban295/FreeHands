"""The terminal page's gateway (freehands/gateway.py): the conversation rebuilt from the store, what the person can
do at each point, and the pipe protocol. Fake harness only. Most of these came over from the web page's tests
when the page moved into the terminal (2026-12-04): the same conversation, now read by the gateway."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from freehands import cli, projects, timeline
from tests import scenarios
from freehands.gateway import Gateway
from freehands.scheduler import Paths
from freehands.store import RuleError, Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = {role: f"fake:tests.scenarios:{role}" for role in ("planner", "implementer", "reviewer")}
REQ = "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。\n第二行原样保留。"


class GatewayCase(unittest.TestCase):
    modes: dict = {}

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("FH_PLAN_MODE", "FH_IMPL_MODE", "FH_REVIEW_MODE", "FH_RULING_MODE")}
        for k in self.saved:
            os.environ.pop(k, None)
        os.environ.update(self.modes)
        self.tmp = tempfile.mkdtemp(prefix="fh-gw-")
        self.home = os.path.join(self.tmp, "home")
        self.assertEqual(cli.main(["--home", self.home, "init", "--planner", FAKE["planner"],
                                   "--implementer", FAKE["implementer"], "--reviewer", FAKE["reviewer"]]), 0)
        self.paths = Paths(self.home)
        self.gw = Gateway(self.home)

    def tearDown(self):
        self.wait_idle()
        self.gw.runner.close()
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wait_idle(self, timeout=60):
        end = time.time() + timeout
        while self.gw.runner.running and time.time() < end:
            time.sleep(0.1)
        self.assertFalse(self.gw.runner.running, "the scheduler thread did not finish")

    def state(self, rid="R-1"):
        self.gw.call("select", {"rid": rid})
        return self.gw.state()

    def kinds(self, rid="R-1"):
        return [i["kind"] for i in self.state(rid)["detail"]["items"]]

    def log(self, rid="R-1"):
        self.gw.call("log", {"on": True})
        try:
            return self.state(rid)["detail"]["log"]
        finally:
            self.gw.call("log", {"on": False})


class Conversation(GatewayCase):
    def test_the_whole_conversation_from_requirement_to_report(self):
        result = self.gw.call("submit", {"text": REQ})
        self.assertEqual(result["requirement_id"], "R-1")
        self.wait_idle()
        st = self.gw.state()
        self.assertEqual(st["selected"], "R-1", "a new requirement becomes the one shown")
        self.assertEqual(st["composer"], {"mode": "approve", "task": "T-1"})
        first = st["detail"]["items"][0]
        self.assertEqual((first["kind"], first["who"], first["text"]), ("requirement", "human", REQ),
                         "the person's words come back exactly as typed")
        self.assertIn("plan", self.kinds())

        self.gw.call("approve", {})
        self.wait_idle()
        st = self.state()
        self.assertEqual(st["detail"]["requirement"]["status"], "delivered")
        self.assertEqual(st["composer"]["mode"], "done")
        items = st["detail"]["items"]
        # Two voices only, and FreeHands speaks only when the person has to read or do something.
        self.assertEqual({i["who"] for i in items}, {"human", "freehands"})
        self.assertFalse(any("agent" in i for i in items), "which harness did what stays in the work log")
        self.assertEqual([i["kind"] for i in items], ["requirement", "plan", "approval", "report"])
        plan = next(i for i in items if i["kind"] == "plan")
        self.assertIn("pager.py", plan["summary"])
        self.assertFalse({"checks", "parts", "spec", "files"} & plan.keys())
        talk = [i for i in items if i["who"] == "freehands"]
        self.assertNotRegex(json.dumps(talk, ensure_ascii=False), r"\b[TCD]-\d", "no internal ids in what is said")
        log = self.log()
        for kind in ("say", "defect", "verdict", "verify", "report", "session"):
            self.assertIn(kind, [i["kind"] for i in log])
        self.assertIsNone(self.state()["detail"]["log"], "the work log is sent only while it is open")

    def test_no_session_token_reaches_the_page(self):
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        self.gw.call("approve", {})
        self.wait_idle()
        self.gw.call("log", {"on": True})
        raw = json.dumps(self.state(), ensure_ascii=False, default=str)
        tokens = [s["token"] for s in Store(self.paths.db).sessions()]
        self.assertTrue(tokens)
        for token in tokens:
            self.assertNotIn(token, raw, "a session token must never reach the page")

    def test_the_list_marks_what_waits_for_the_person(self):
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        st = self.gw.state()
        self.assertEqual(st["requirements"][0]["id"], "R-1")
        self.assertTrue(st["requirements"][0]["waiting"])
        self.assertFalse(st["running"])

    def test_what_the_person_says_instead_of_approving_sets_the_plan_aside_and_the_planner_plans_again(self):
        # The terminal page's "自定义输入…" under a plan is a turn of the conversation (v0.12, design 5.13).
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        note = "检查项太少，\n请把错误信息也列出来"
        with self.assertRaisesRegex(RuleError, "unknown method"):
            self.gw.call("replan", {"note": note})
        self.gw.call("say", {"text": note})
        self.wait_idle()
        items = self.state()["detail"]["items"]
        said = next(i for i in items if i["kind"] == "say")
        self.assertEqual((said["who"], said["text"], said["objects"]), ("human", note, True))
        self.assertEqual([i["kind"] for i in items], ["requirement", "plan", "say", "plan"])
        self.assertEqual([i["voided"] for i in items if i["kind"] == "plan"], [True, False])
        self.assertEqual(self.state()["composer"], {"mode": "approve", "task": "T-2"})

    def test_between_approval_and_delivery_the_person_cannot_say_a_turn(self):
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        store = Store(self.paths.db)
        try:  # approved, with no scheduler run in between
            store.act("human", "human", "approve_plan", requirement_id="R-1")
        finally:
            store.close()
        with self.assertRaisesRegex(RuleError, "the work is under way"):
            self.gw.call("say", {"text": "再加一条"})
        with self.assertRaises(RuleError):
            self.gw.call("start", {})

    def test_a_refusal_comes_back_as_the_rule(self):
        with self.assertRaisesRegex(RuleError, "no requirement is shown"):
            self.gw.call("approve", {})
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        self.gw.call("approve", {})
        with self.assertRaisesRegex(RuleError, "only a plan awaiting approval"):
            self.gw.call("approve", {})

    def test_it_opens_on_the_newest_requirement_until_that_one_is_finished(self):
        self.assertIsNone(self.gw.selected)
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        self.assertEqual(Gateway(self.home, autorun=False).selected, "R-1")
        self.gw.call("approve", {})
        self.wait_idle()
        self.assertIsNone(Gateway(self.home, autorun=False).selected, "a delivered one: the page opens on a new one")


class Talk(GatewayCase):
    """Before the plan the planner asks in the conversation (v0.12): the person answers in their own words in the
    input box, or presses ctrl+s ("start": stop asking, plan with what you have)."""
    modes = {"FH_PLAN_MODE": "ask"}

    def test_the_planner_asks_and_the_person_answers_in_their_own_words(self):
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        st = self.state()
        self.assertEqual(st["detail"]["requirement"]["status"], "talking")
        self.assertEqual(st["composer"], {"mode": "talk", "can_start": True})
        asked = st["detail"]["items"][-1]
        self.assertEqual((asked["kind"], asked["who"], asked["text"]), ("ask", "freehands", scenarios.QUESTION))
        said = "就用 ValueError，\n消息里写明是哪个参数"
        self.gw.call("say", {"text": said})
        self.wait_idle()
        items = self.state()["detail"]["items"]
        self.assertEqual([i["kind"] for i in items], ["requirement", "ask", "say", "plan"])
        self.assertEqual(next(i for i in items if i["kind"] == "say")["text"], said)
        self.assertEqual(self.state()["composer"]["mode"], "approve")

    def test_start_stops_the_questions_and_the_plan_still_waits_for_approval(self):
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        self.gw.call("start", {})
        self.wait_idle()
        st = self.state()
        self.assertEqual([i["kind"] for i in st["detail"]["items"]], ["requirement", "ask", "start", "plan"])
        self.assertEqual((st["detail"]["requirement"]["status"], st["composer"]["mode"]), ("awaiting_approval", "approve"))
        with self.assertRaisesRegex(RuleError, "approve it, or say what should change"):
            self.gw.call("start", {})

    def test_an_empty_turn_is_refused(self):
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        with self.assertRaisesRegex(RuleError, "say something"):
            self.gw.call("say", {"text": "  "})
        self.assertEqual(self.state()["composer"]["mode"], "talk")


class PlannerAsksDuringWork(GatewayCase):
    """After approval only the planner asks the person (v0.12): its options are words to read, so the person may
    write their own answer instead ("自定义输入…"), and the question sits before its answer."""
    modes = {"FH_REVIEW_MODE": "picky", "FH_RULING_MODE": "extend"}

    def test_their_own_words_instead_of_an_option(self):
        self.gw.call("submit", {"text": REQ})
        self.wait_idle()
        self.gw.call("approve", {})
        self.wait_idle(120)
        c = self.state()["composer"]
        self.assertEqual(c["mode"], "answer")
        self.assertTrue(c["free"], "the planner's options carry no effect of their own")
        log = self.log()
        q = [n for n, i in enumerate(log) if i["kind"] == "decision"]
        self.assertEqual(log[q[-1]]["who"], "planner", "only the planner asks")
        with self.assertRaisesRegex(RuleError, "write your answer"):
            self.gw.call("answer", {"decision": c["decision"], "choice": None, "note": "  "})
        own = "别再改了，按现在的样子交付"
        self.gw.call("answer", {"decision": c["decision"], "choice": None, "note": own})
        items = self.state()["detail"]["items"]
        answer = next(i for i in items if i["kind"] == "answer")
        self.assertEqual((answer["choice"], answer["text"]), (None, own), "no option is shown as chosen")
        kinds = [i["kind"] for i in items]
        self.assertLess(kinds.index("decision"), kinds.index("answer"), "the question comes before its answer")
        with self.assertRaisesRegex(RuleError, "already answered"):
            self.gw.call("answer", {"decision": c["decision"], "choice": 0})
        self.wait_idle(120)


class ComposerUnit(unittest.TestCase):
    def test_new_when_nothing_is_selected(self):
        self.assertEqual(timeline.composer(None, None, False), {"mode": "new"})


PARTS = [
    {"name": "base", "title": "数据和接口", "spec": "Write base.py.", "files": ["base.py"],
     "checks": ["base.py exists.", "base.py says done."], "depends_on": [], "review_first": True},
    {"name": "ui", "title": "界面", "spec": "Write ui.py.", "files": ["ui.py"],
     "checks": ["ui.py exists.", "ui.py says done."], "depends_on": ["base"]},
]


class PlanForThePerson(GatewayCase):
    def test_while_it_works_the_page_names_the_stage_only(self):
        self.wait_idle()  # the gateway's first run is over: nothing will tidy away the session made below
        store = Store(self.paths.db)
        try:
            rid = store.act("human", "human", "submit_requirement", text="分几部分做。")["requirement_id"]
            store.act("planner", "planner", "reply", requirement_id=rid, kind="settled", reading="分几部分做。")
            store.act("scheduler", "system", "begin_scan", requirement_id=rid)  # design 5.14: scanned before the plan
            store.act("codex", "reviewer", "report_scan", requirement_id=rid, asked="P1", code="nothing yet")
            ids = store.act("planner", "planner", "create_plan", requirement_id=rid, summary="先接口后界面。",
                            tasks=list(PARTS))["parts"]
            store.act("human", "human", "approve_plan", requirement_id=rid)
            store.act("system", "system", "start_work", requirement_id=rid, task_id=ids["base"])
            store.act("system", "system", "begin_session", requirement_id=rid, task_id=ids["base"], agent="dsh",
                      role="implementer", purpose="implement")
        finally:
            store.close()
        quiet = Gateway(self.home, autorun=False)  # no scheduler: the session above stays "running"
        quiet.call("select", {"rid": rid})
        items = quiet.state()["detail"]["items"]
        self.assertEqual([i["kind"] for i in items], ["requirement", "plan", "approval", "working"])
        self.assertEqual(items[-1]["doing"], "写代码")
        self.assertNotIn("数据和接口", json.dumps(items, ensure_ascii=False), "no part is named while it works")


class Pipes(unittest.TestCase):
    """The real process, over its pipes, as the terminal page starts it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-pipe-")
        self.home = os.path.join(self.tmp, "home")
        self.assertEqual(cli.main(["--home", self.home, "init", "--planner", FAKE["planner"],
                                   "--implementer", FAKE["implementer"], "--reviewer", FAKE["reviewer"]]), 0)
        env = dict(os.environ, PYTHONPATH=ROOT)
        self.proc = subprocess.Popen([sys.executable, "-m", "freehands", "--home", self.home, "gateway"], env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.communicate()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self) -> dict:
        line = self.proc.stdout.readline()
        self.assertTrue(line, "the gateway closed its output")
        return json.loads(line)

    def until(self, test, limit=200):
        for _ in range(limit):
            msg = self.read()
            if test(msg):
                return msg
        self.fail("never came")

    def test_state_first_then_answers_and_new_state_and_it_exits_when_the_page_goes(self):
        first = self.read()
        self.assertEqual(first["type"], "state")
        self.assertEqual(first["state"]["composer"], {"mode": "new"})
        self.proc.stdin.write(json.dumps({"id": 1, "method": "submit", "params": {"text": REQ}}) + "\n")
        self.proc.stdin.flush()
        result = self.until(lambda m: m["type"] == "result")
        self.assertEqual((result["id"], result["result"]["requirement_id"]), (1, "R-1"))
        self.until(lambda m: m["type"] == "state" and m["state"]["composer"]["mode"] == "approve")
        self.proc.stdin.write(json.dumps({"id": 2, "method": "approve", "params": {"x": 1}}) + "\n")
        self.proc.stdin.write("not json\n")
        self.proc.stdin.flush()
        self.until(lambda m: m["type"] == "result" and m["id"] is None and "bad request" in m["error"])
        self.proc.stdin.close()
        self.assertEqual(self.proc.wait(60), 0)
        rest = self.proc.stdout.read()
        for line in filter(None, rest.splitlines()):
            json.loads(line)  # only protocol lines on standard output, even with the scheduler's work in between


class ProjectFolders(unittest.TestCase):
    """`freehands` in a folder opens it as a project, the way an editor opens a folder."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-proj-")
        self.saved = os.environ.get("FREEHANDS_REGISTRY")
        os.environ["FREEHANDS_REGISTRY"] = os.path.join(self.tmp, "projects.json")

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("FREEHANDS_REGISTRY", None)
        else:
            os.environ["FREEHANDS_REGISTRY"] = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def repo(self, name="proj", files=("README.md",), commit=True):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
        for f in files:
            with open(os.path.join(path, f), "w") as fh:
                fh.write("x\n")
        if commit and files:
            subprocess.run(["git", "-C", path, "add", "-A"], check=True)
            subprocess.run(["git", "-C", path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                           check=True)
        return path

    def test_a_repository_becomes_a_project_with_its_data_inside_and_excluded(self):
        path = self.repo()
        p = projects.open_folder(path)
        self.assertEqual(p["home"], os.path.join(os.path.realpath(path), ".freehands"))
        self.assertTrue(p["exists"])
        status = subprocess.run(["git", "-C", path, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(status, "", "the project's data stays out of git status")

    def test_a_folder_inside_a_repository_opens_the_whole_repository(self):
        path = self.repo()
        os.makedirs(os.path.join(path, "sub"))
        self.assertEqual(projects.open_folder(os.path.join(path, "sub"))["path"], os.path.realpath(path))

    def test_a_folder_with_files_but_no_repository_is_refused_and_left_alone(self):
        path = os.path.join(self.tmp, "loose")
        os.makedirs(path)
        open(os.path.join(path, "a.txt"), "w").close()
        with self.assertRaises(projects.FolderError) as caught:
            projects.open_folder(path)
        self.assertEqual(caught.exception.code, "not_git")
        self.assertFalse(os.path.exists(os.path.join(path, ".git")))

    def test_the_cli_refuses_a_loose_folder_before_looking_for_node(self):
        path = os.path.join(self.tmp, "loose")
        os.makedirs(path)
        open(os.path.join(path, "a.txt"), "w").close()
        self.assertEqual(cli.main(["tui", path]), 1)


if __name__ == "__main__":
    unittest.main()
