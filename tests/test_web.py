"""The web page's server: the conversation rebuilt from the store, what the person can do at each
point, and that only this page, on this machine, can write to the store. Fake harness only."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

from freehands import cli
from freehands.scheduler import Paths
from freehands.store import ROUND_LIMIT, Store
from freehands.web import projects, server, timeline
from tests import scenarios

FAKE = {role: f"fake:tests.scenarios:{role}" for role in ("planner", "implementer", "reviewer")}
REQ = "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。\n第二行原样保留。"
LOGO_PATHS = (
    "M24 8 A16 16 0 0 1 39.76 26.78",
    "M37.86 32 A16 16 0 0 1 13.72 36.26",
    "M10.14 32 A16 16 0 0 1 18.53 8.96",
    "M18 24.5 L22.5 29 L30.5 19.5",
)
DARK_LOGO_INKS = ("#7c8cff", "#3fb97a", "#e56b6f", "#e6eaf0")
LIGHT_LOGO_INKS = ("#4353c9", "#1f8a52", "#c83a3f", "#18202c")



class WebCase(unittest.TestCase):
    modes: dict = {}

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("FH_PLAN_MODE", "FH_IMPL_MODE", "FH_REVIEW_MODE", "FH_RULING_MODE")}
        for k in self.saved:
            os.environ.pop(k, None)
        os.environ.update(self.modes)
        self.tmp = tempfile.mkdtemp(prefix="fh-web-")
        self.home = os.path.join(self.tmp, "home")
        self.assertEqual(cli.main(["--home", self.home, "init", "--planner", FAKE["planner"],
                                   "--implementer", FAKE["implementer"], "--reviewer", FAKE["reviewer"]]), 0)
        self.paths = Paths(self.home)
        self.saved_registry = os.environ.get("FREEHANDS_REGISTRY")
        os.environ["FREEHANDS_REGISTRY"] = os.path.join(self.tmp, "projects.json")
        self.pid = projects.remember_home(self.home, Store(self.paths.db).config("repo"))["id"]
        self.open_projects = server.Projects()
        self.runner = self.open_projects.get(self.pid)[1]
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.open_projects))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.wait_idle()
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.saved_registry is None:
            os.environ.pop("FREEHANDS_REGISTRY", None)
        else:
            os.environ["FREEHANDS_REGISTRY"] = self.saved_registry
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- helpers ---------------------------------------------------------------------------

    def request(self, method, path, body=None, headers=None, host=None):
        if path.startswith(("/api/requirements", "/api/decisions", "/api/run")):
            path = f"/api/p/{self.pid}{path[len('/api'):]}"  # this project's routes
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None:
            hdrs.update({"Content-Type": "application/json", "X-FreeHands": "1"})
        elif path.startswith("/api/"):
            hdrs["X-FreeHands"] = "1"  # as the page sends it
        hdrs.update(headers or {})
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(raw)
        except ValueError:
            return resp.status, raw.decode()

    def post(self, path, body):
        return self.request("POST", path, body)

    def wait_idle(self, timeout=60):
        end = time.time() + timeout
        while self.runner.running and time.time() < end:
            time.sleep(0.1)
        self.assertFalse(self.runner.running, "the scheduler thread did not finish")

    def detail(self, rid="R-1"):
        status, data = self.request("GET", f"/api/requirements/{rid}")
        self.assertEqual(status, 200, data)
        return data

    def kinds(self, rid="R-1"):
        return [i["kind"] for i in self.detail(rid)["items"]]

    def log(self, rid="R-1"):
        status, data = self.request("GET", f"/api/requirements/{rid}?log=1")
        self.assertEqual(status, 200, data)
        return data["log"]


class PageAndGuards(WebCase):
    def test_the_page_and_its_files_are_served(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        linked = re.findall(r'(?:src|href)="(/static/[^"]+)"', body)
        self.assertTrue(any(name.endswith(".js") for name in linked), "the page loads its scripts")
        self.assertTrue(any(name.endswith(".css") for name in linked), "the page loads its stylesheet")
        for name in linked:
            self.assertEqual(self.request("GET", name)[0], 200, name)

    def test_files_outside_the_static_folder_are_not_served(self):
        for path in ("/static/../server.py", "/static/..%2fserver.py", "/static/../../store.py"):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_a_post_without_the_page_header_is_refused(self):
        status, _ = self.request("POST", "/api/requirements", body={"text": "x"}, headers={"X-FreeHands": ""})
        self.assertEqual(status, 403)
        self.assertEqual(Store(self.paths.db).requirements(), [], "nothing was written")

    def test_a_get_to_the_api_without_the_page_header_is_refused(self):
        # A fetcher on this machine that a web page steers (a researcher's web fetch, design 5.11) sends no header.
        for path in ("/api/projects", "/api/fs", f"/api/p/{self.pid}/requirements"):
            self.assertEqual(self.request("GET", path, headers={"X-FreeHands": ""})[0], 403, path)
        self.assertEqual(self.request("GET", "/")[0], 200, "the page itself is still served")

    def test_a_request_for_another_host_name_is_refused(self):
        # A page on another site that resolves its own name to 127.0.0.1 (DNS rebinding) sends its own Host.
        self.assertEqual(self.request("GET", "/api/requirements", host="evil.example:8765")[0], 403)
        self.assertEqual(self.request("POST", "/api/requirements", body={"text": "x"}, host="evil.example")[0], 403)

    def test_a_refusal_comes_back_as_409_with_the_rule(self):
        status, data = self.post("/api/requirements", {"text": "   "})
        self.assertEqual(status, 409)
        self.assertIn("needs some text", data["error"])

    def test_a_non_object_body_is_a_bad_request(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/requirements", body="[1]", headers={
            "Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", "X-FreeHands": "1"})
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()

    def test_unknown_requirement_is_404(self):
        self.assertEqual(self.request("GET", "/api/requirements/R-9")[0], 404)


class Conversation(WebCase):
    def test_the_whole_conversation_from_requirement_to_report(self):
        status, data = self.post("/api/requirements", {"text": REQ})
        self.assertEqual(status, 200, data)
        self.wait_idle()
        d = self.detail()
        self.assertEqual(d["composer"], {"mode": "approve", "task": "T-1"})
        first = d["items"][0]
        self.assertEqual((first["kind"], first["who"], first["text"]), ("requirement", "human", REQ),
                         "the person's words come back exactly as typed")
        self.assertIn("plan", self.kinds())

        # Nothing is added at approval any more (design 5.13): words sent that way are refused, not dropped.
        status, data = self.post("/api/requirements/R-1/approve", {"add": ["错误信息要写明参数"]})
        self.assertEqual(status, 400, data)
        self.assertIn("作为一轮对话", data["error"])
        self.assertEqual(self.detail()["requirement"]["status"], "awaiting_approval")
        self.assertEqual(self.post("/api/requirements/R-1/approve", {})[0], 200)
        self.wait_idle()
        d = self.detail()
        self.assertEqual(d["requirement"]["status"], "delivered")
        self.assertEqual(d["composer"]["mode"], "done")
        # The conversation has two voices only: the person and FreeHands. No agent, no session.
        self.assertEqual({i["who"] for i in d["items"]}, {"human", "freehands"})
        self.assertFalse(any("agent" in i for i in d["items"]), "which harness did what stays in the work log")
        # FreeHands speaks only when the person has to read or do something (2026-11-29): the plan they
        # approve and the report. The review that found a defect and the rework stay in the work log.
        kinds = [i["kind"] for i in d["items"]]
        self.assertEqual(kinds, ["requirement", "plan", "approval", "report"])
        plan = next(i for i in d["items"] if i["kind"] == "plan")
        self.assertIn("pager.py", plan["summary"], "the planner explains the plan to the person")
        self.assertFalse({"checks", "parts", "spec", "files"} & plan.keys(),
                         "the person approves from the summary: checks, parts and specs are the work log's")
        approval = next(i for i in d["items"] if i["kind"] == "approval")
        self.assertEqual((approval["who"], approval["add"]), ("human", []))
        talk = [i for i in d["items"] if i["who"] == "freehands"]
        self.assertNotRegex(json.dumps(talk, ensure_ascii=False), r"\b[TCD]-\d", "no internal ids in what is said")
        # The work log still has everything, agents included.
        log = self.log()
        for kind in ("say", "defect", "verdict", "verify", "report", "session"):
            self.assertIn(kind, [i["kind"] for i in log])
        defect = next(i for i in log if i["kind"] == "defect")
        self.assertEqual((defect["who"], defect["check"]), ("reviewer", "C-2"))
        self.assertTrue(defect["check_text"], "a defect shows the words of the check it cites")

    def test_items_are_in_order_and_carry_no_session_token(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        self.post("/api/requirements/R-1/approve", {})
        self.wait_idle()
        _, raw = self.request("GET", "/api/requirements/R-1")
        tokens = [s["token"] for s in Store(self.paths.db).sessions()]
        self.assertTrue(tokens)
        for token in tokens:
            self.assertNotIn(token, json.dumps(raw), "a session token must never reach the page")
        stamps = [i["order"] for i in raw["items"] if i["kind"] != "working"]
        self.assertTrue(stamps)
        self.assertEqual(stamps, sorted(stamps))

    def test_the_list_marks_what_waits_for_the_person(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        _, data = self.request("GET", "/api/requirements")
        self.assertEqual(data["requirements"][0]["id"], "R-1")
        self.assertTrue(data["requirements"][0]["waiting"])
        self.assertFalse(data["running"])

    def test_what_the_person_says_instead_of_approving_is_kept_verbatim_and_the_planner_plans_again(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        note = "检查项太少，\n请把错误信息也列出来"
        self.assertEqual(self.post("/api/requirements/R-1/replan", {"note": note})[0], 404, "replan is gone")
        self.assertEqual(self.post("/api/requirements/R-1/say", {"text": note})[0], 200)
        self.wait_idle()
        items = self.detail()["items"]
        said = next(i for i in items if i["kind"] == "say")
        self.assertEqual((said["who"], said["text"], said["objects"]), ("human", note, True))
        self.assertEqual([i["voided"] for i in items if i["kind"] == "plan"], [True, False])
        self.assertEqual([i["kind"] for i in items], ["requirement", "plan", "say", "plan"])
        logged = next(i for i in self.log() if i["kind"] == "say" and i["who"] == "human")
        self.assertIn("T-1 作废", logged["verb"])
        self.assertEqual(self.detail()["composer"], {"mode": "approve", "task": "T-2"})

    def test_between_approval_and_delivery_the_person_cannot_say_a_turn(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        store = Store(self.paths.db)
        try:  # approved, with no scheduler run in between
            store.act("human", "human", "approve_plan", requirement_id="R-1")
        finally:
            store.close()
        status, data = self.post("/api/requirements/R-1/say", {"text": "再加一条"})
        self.assertEqual(status, 409)
        self.assertIn("the work is under way", data["error"])
        self.assertEqual(self.post("/api/requirements/R-1/start", {})[0], 409)


class Questions(WebCase):
    modes = {"FH_PLAN_MODE": "ask"}

    def test_the_planner_asks_in_the_conversation_and_the_person_answers_in_their_own_words(self):
        # Design 5.13: before the plan there are no options to pick: FreeHands asks, the person says.
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        d = self.detail()
        self.assertEqual(d["requirement"]["status"], "talking")
        self.assertEqual(d["composer"], {"mode": "talk", "can_start": True})
        asked = d["items"][-1]
        self.assertEqual((asked["kind"], asked["who"], asked["status"], asked["text"]),
                         ("ask", "freehands", "open", scenarios.QUESTION), "the planner's turn is FreeHands speaking")
        self.assertFalse([i for i in d["items"] if i["kind"] == "decision"])
        self.assertNotIn("working", [i["kind"] for i in d["items"]], "no stage line while it is the person's turn")
        logged = next(i for i in self.log() if i["kind"] == "say" and i.get("verb") == "问人")
        self.assertEqual((logged["who"], logged["text"]), ("planner", scenarios.QUESTION))
        _, data = self.request("GET", "/api/requirements")
        self.assertTrue(data["requirements"][0]["waiting"])

        said = "就用 ValueError，\n消息里写明是哪个参数"
        status, data = self.post("/api/requirements/R-1/say", {"text": said})
        self.assertEqual(status, 200, data)
        self.wait_idle()
        items = self.detail()["items"]
        self.assertEqual([i["kind"] for i in items], ["requirement", "ask", "say", "plan"])
        turn = next(i for i in items if i["kind"] == "say")
        self.assertEqual((turn["who"], turn["text"], turn["objects"]), ("human", said, False))
        self.assertEqual(next(i for i in items if i["kind"] == "ask")["status"], "answered")
        self.assertEqual({i["who"] for i in items}, {"human", "freehands"})
        self.assertEqual(self.detail()["composer"]["mode"], "approve")

    def test_start_stops_the_questions_and_the_plan_still_waits_for_approval(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        status, data = self.post("/api/requirements/R-1/start", {})
        self.assertEqual(status, 200, data)
        self.wait_idle()
        d = self.detail()
        self.assertEqual([i["kind"] for i in d["items"]], ["requirement", "ask", "start", "plan"])
        self.assertEqual(next(i for i in d["items"] if i["kind"] == "start")["who"], "human")
        self.assertEqual((d["requirement"]["status"], d["composer"]["mode"]), ("awaiting_approval", "approve"))
        status, data = self.post("/api/requirements/R-1/start", {})
        self.assertEqual(status, 409)
        self.assertIn("approve it, or say what should change", data["error"])

    def test_an_empty_turn_is_refused(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        status, data = self.post("/api/requirements/R-1/say", {"text": "  "})
        self.assertEqual(status, 409)
        self.assertIn("say something", data["error"])
        self.assertEqual(self.detail()["composer"]["mode"], "talk")


class Ordering(WebCase):
    modes = {"FH_REVIEW_MODE": "picky", "FH_RULING_MODE": "extend"}

    def test_a_question_the_rules_raise_comes_after_its_cause(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        self.post("/api/requirements/R-1/approve", {})
        self.wait_idle(120)
        items = self.log()
        q = [n for n, i in enumerate(items) if i["kind"] == "decision"]
        self.assertTrue(q, "the round limit was used up twice, so the planner asked the person (design 5.12)")
        self.assertEqual(items[q[-1]]["who"], "planner", "only the planner asks")
        # Its cause: the review that went past the limit, and then the planner's ruling session, which asked.
        before = items[:q[-1]]
        verdicts = [n for n, i in enumerate(before) if i["kind"] == "verdict"]
        self.assertEqual(before[verdicts[-1]]["verdict"], "request_changes")
        asked_in = [i for i in before[verdicts[-1] + 1:] if i["kind"] == "session"][-1]
        self.assertEqual((asked_in["role"], asked_in["purpose"]), ("planner", "裁定"), "the session that asked")
        self.assertTrue(any(i["kind"] == "say" and "放行留言" in i["verb"] for i in before), "the first ruling is in the log")


class ComposerUnit(unittest.TestCase):
    def test_new_when_nothing_is_selected(self):
        self.assertEqual(timeline.composer(None, None, False), {"mode": "new"})


PARTS = [
    {"name": "base", "title": "数据和接口", "spec": "Write base.py.", "files": ["base.py"],
     "checks": ["base.py exists.", "base.py says done."], "depends_on": [], "review_first": True},
    {"name": "ui", "title": "界面", "spec": "Write ui.py.", "files": ["ui.py"],
     "checks": ["ui.py exists.", "ui.py says done."], "depends_on": ["base"]},
    {"name": "report", "title": "报告", "spec": "Write report.py.", "files": ["report.py"],
     "checks": ["report.py exists.", "report.py says done."], "depends_on": ["base", "ui"]},
]
PLAN_SUMMARY = "先搭好数据和接口，再写界面，最后整理成报告。"


class PlanForThePerson(WebCase):
    """2026-11-29: the person approves from the planner's summary alone, and between that and the report
    the page says only which stage the work is in. Parts, checks and progress stay in the work log."""

    def make_plan(self, parts=PARTS):
        store = Store(self.paths.db)
        try:
            rid = store.act("human", "human", "submit_requirement", text="分几部分做。")["requirement_id"]
            store.act("planner", "planner", "reply", requirement_id=rid, kind="settled", reading="分几部分做。")
            store.act("scheduler", "system", "begin_scan", requirement_id=rid)  # design 5.14: scanned before the plan
            store.act("codex", "reviewer", "report_scan", requirement_id=rid, asked="P1", code="nothing yet")
            made = store.act("planner", "planner", "create_plan", requirement_id=rid,
                             summary=PLAN_SUMMARY, tasks=list(parts))
            return rid, made["parts"]
        finally:
            store.close()

    def test_the_plan_the_person_sees_is_the_summary_only(self):
        rid, _ = self.make_plan()
        d = self.detail(rid)
        self.assertNotIn("progress", d, "no multi-part progress reaches the page")
        plan = next(i for i in d["items"] if i["kind"] == "plan")
        self.assertEqual(plan["summary"], PLAN_SUMMARY)
        self.assertFalse({"parts", "checks", "spec", "files", "title"} & plan.keys())
        self.assertEqual(d["composer"]["mode"], "approve")
        log = [i for i in self.log(rid) if i["kind"] == "plan"]
        self.assertEqual([i["title"] for i in log], ["数据和接口", "界面", "报告"], "the parts are in the work log")
        self.assertTrue(all(i["checks"] for i in log))

    def test_a_line_the_person_adds_goes_through_the_conversation_and_voids_the_whole_plan(self):
        # Until v0.12 a line added at approval became a check on one part. Now it is a turn of the conversation:
        # the plan of parts is set aside as a whole, and the planner plans again with the person's words.
        rid, ids = self.make_plan()
        status, data = self.post(f"/api/requirements/{rid}/approve", {"add": ["报告里要有总计"]})
        self.assertEqual(status, 400, data)
        status, data = self.post(f"/api/requirements/{rid}/say", {"text": "报告里要有总计"})
        self.assertEqual(status, 200, data)
        self.assertEqual(sorted(data["result"]["voided"]), sorted(ids.values()))
        store = Store(self.paths.db)
        try:
            self.assertEqual([c for i in ids.values() for c in store.checks(i) if c["source"] == "human"], [])
            self.assertEqual(store._check_quote(rid, "要有总计"), "要有总计")
        finally:
            store.close()
        plan = next(i for i in self.detail(rid)["items"] if i["kind"] == "plan")
        self.assertTrue(plan["voided"], "every part is void: the summary shows as set aside")

    def test_while_it_works_the_page_names_the_stage_only(self):
        rid, ids = self.make_plan()
        store = Store(self.paths.db)
        try:
            store.act("human", "human", "approve_plan", requirement_id=rid)
            store.act("system", "system", "start_work", requirement_id=rid, task_id=ids["base"])
            for tid in (ids["base"], ids["ui"]):
                store.act("system", "system", "begin_session", requirement_id=rid, task_id=tid, agent="dsh",
                          role="implementer", purpose="implement")
        finally:
            store.close()
        items = self.detail(rid)["items"]
        self.assertEqual([i["kind"] for i in items], ["requirement", "plan", "approval", "working"])
        working = items[-1]
        self.assertEqual(working["doing"], "写代码")
        raw = json.dumps(items, ensure_ascii=False)
        for title in ("数据和接口", "界面"):
            self.assertNotIn(f"「{title}」", raw, "no part is named while the work goes on")


class WorkbenchAssets(WebCase):
    """The page is one local workbench, warm paper and ink, with nothing fetched from elsewhere.

    The page is built from web/ (Next.js, exported to plain files) and committed under
    freehands/web/static/. What is checked here is what the server hands out, plus the sources the
    build was made from: no Node is needed to run these tests."""

    WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
    SOURCES = ("src", "public", "package.json", "package-lock.json", "next.config.mjs", "postcss.config.mjs",
               "tsconfig.json")

    def fetch(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{self.port}"})
        response = conn.getresponse()
        body = response.read().decode()
        result = (response.status, response.getheader("Content-Type"),
                  response.getheader("Content-Security-Policy"), body)
        conn.close()
        return result

    def linked(self, body):
        return re.findall(r'(?:src|href)="([^"]+)"', body)

    def source(self, *parts):
        with open(os.path.join(self.WEB, *parts), encoding="utf-8") as f:
            return f.read()

    def source_files(self, *suffixes):
        for root, _, names in os.walk(os.path.join(self.WEB, "src")):
            for name in sorted(names):
                if name.endswith(suffixes):
                    yield os.path.join(root, name)

    def test_the_page_runs_under_the_strict_policy_with_nothing_inline(self):
        status, kind, csp, body = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", kind)
        self.assertEqual(csp, "default-src 'self'; style-src 'self'; script-src 'self'")
        for attrs, inner in re.findall(r"<script([^>]*)>(.*?)</script>", body, re.S):
            # every script is a file of ours; the one block with content is data, not code
            self.assertTrue('src="/static/' in attrs or 'type="application/json"' in attrs, attrs)
            if "src=" in attrs:
                self.assertEqual(inner.strip(), "")
        self.assertNotIn("<style", body.lower())
        self.assertNotIn("style=", body)
        self.assertNotIn("http://", body)
        self.assertNotIn("https://", body)
        self.assertNotIn('id="progress-bar"', body, "the page names the stage, not the parts")

    def test_everything_the_page_links_is_ours_and_served_with_its_type(self):
        _, _, _, body = self.fetch("/")
        names = self.linked(body)
        self.assertTrue(names)
        kinds = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
        for name in names:
            self.assertTrue(name.startswith("/static/"), f"{name} is not served from this machine")
            status, kind, csp, _ = self.fetch(name)
            self.assertEqual(status, 200, name)
            self.assertIn(kinds[os.path.splitext(name)[1]], kind, name)
            self.assertEqual(csp, "default-src 'self'; style-src 'self'; script-src 'self'")

    def test_the_page_links_the_tab_icon(self):
        _, _, _, body = self.fetch("/")
        self.assertRegex(body, r'<link rel="icon" href="/static/logo\.svg" type="image/svg\+xml"\s*/?>')

    def test_the_tab_icon_is_the_same_local_closed_loop_svg(self):
        status, kind, _, body = self.fetch("/static/logo.svg")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", kind)
        self.assertIn('xmlns="http://www.w3.org/2000/svg"', body)
        self.assertRegex(body, r'viewBox="0 0 48 48"')
        for path in LOGO_PATHS:
            self.assertIn(f'<path d="{path}"', body)
        for ink in DARK_LOGO_INKS:
            self.assertIn(ink, body)
        self.assertNotIn("<style", body.lower())

    def test_the_page_draws_the_closed_loop_logo_in_the_theme_inks(self):
        logo = self.source("src", "components", "app", "Logo.tsx")
        self.assertIn('viewBox="0 0 48 48"', logo)
        for path in LOGO_PATHS:
            self.assertIn(f'd="{path}"', logo)
        for ink in ("--ink-plan", "--ink-impl", "--ink-rev", "--ink-check"):
            self.assertIn(f"var({ink})", logo)
        css = self.source("src", "styles", "globals.css")
        dark, rest = css.split(':root[data-theme="light"]', 1)
        light = rest.split("}", 1)[0]
        for ink in DARK_LOGO_INKS:
            self.assertIn(ink, dark)
        for ink in LIGHT_LOGO_INKS:
            self.assertIn(ink, light)

    def test_the_css_is_one_local_dark_first_workbench_in_warm_paper_and_ink(self):
        css = self.source("src", "styles", "globals.css")
        dark, rest = css.split(':root[data-theme="light"]', 1)
        light = rest.split("}", 1)[0]
        self.assertIn("--background: #161412;", dark)
        self.assertIn("--card: #221f1b;", dark)
        self.assertIn("--background: #f8f5ef;", light)
        self.assertIn("--card: #fdfbf7;", light)
        self.assertRegex(css, r"--head:[^;]*serif;", "headings are set in a serif")
        self.assertRegex(css, r"--sans:[^;]*PingFang SC", "system fonts, Chinese first")
        self.assertNotIn("linear-gradient", css)
        # and the stylesheet the server hands out is built from it
        _, _, _, page = self.fetch("/")
        sheets = [name for name in self.linked(page) if name.endswith(".css")]
        built = "".join(self.fetch(name)[3] for name in sheets)
        for value in ("#161412", "#f8f5ef", "Songti SC", "1100px", "760px"):
            self.assertIn(value, built)
        self.assertNotIn("@import", built)
        self.assertNotRegex(built, r"url\(\s*['\"]?(?:https?:)?//", "no font or image is fetched from elsewhere")

    def test_amber_means_waiting_on_the_person_and_the_page_shows_no_progress_bar(self):
        chip = self.source("src", "components", "app", "StatusChip.tsx")
        self.assertIn("text-wait", chip)
        for path in self.source_files(".tsx"):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("progressbar", text, path)
            self.assertNotIn("<Progress", text, f"{path}: the page names the stage, not the parts")

    def test_the_sources_fetch_nothing_and_never_build_html_from_strings(self):
        for path in self.source_files(".ts", ".tsx", ".css"):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("http://", text, path)
            self.assertNotIn("https://", text, path)
            self.assertNotIn("dangerouslySetInnerHTML", text, f"{path}: every dynamic string goes in as text")
            self.assertNotIn("innerHTML", text, path)
            self.assertNotIn("next/font", text, f"{path}: fonts are the system's own")

    def test_the_theme_is_set_before_the_first_paint_by_a_file_of_ours(self):
        _, _, _, page = self.fetch("/")
        self.assertIn('data-theme="dark"', page, "dark is the default")
        self.assertIn('src="/static/theme.js"', page)
        status, kind, _, script = self.fetch("/static/theme.js")
        self.assertEqual(status, 200)
        self.assertIn("text/javascript", kind)
        self.assertIn("freehands-theme", script)
        self.assertIn("freehands-theme", self.source("src", "components", "app", "App.tsx"))

    def test_the_committed_build_was_made_from_the_sources_in_this_checkout(self):
        """web/tools/publish.mjs stamps the build with a hash of its sources; the same walk here."""
        digest = hashlib.sha256()

        def files(path):
            if os.path.isfile(path):
                return [path]
            if not os.path.isdir(path):
                return []
            return [f for name in sorted(os.listdir(path)) for f in files(os.path.join(path, name))]

        for entry in self.SOURCES:
            for path in files(os.path.join(self.WEB, entry)):
                digest.update(os.path.relpath(path, self.WEB).replace(os.sep, "/").encode())
                digest.update(b"\0")
                with open(path, "rb") as f:
                    digest.update(f.read())
                digest.update(b"\0")
        with open(os.path.join(server.STATIC, "build.json"), encoding="utf-8") as f:
            stamped = json.load(f)["sources"]
        self.assertEqual(stamped, digest.hexdigest(),
                         "web/ changed after the last build: run `npm run build` in web/ and commit the result")


if __name__ == "__main__":
    unittest.main()


class ProjectFolders(unittest.TestCase):
    """Opening folders as projects: what is accepted, what is refused, and that nothing of the
    person's files is committed on their behalf."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-proj-")
        self.saved = os.environ.get("FREEHANDS_REGISTRY")
        os.environ["FREEHANDS_REGISTRY"] = os.path.join(self.tmp, "registry", "projects.json")

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("FREEHANDS_REGISTRY", None)
        else:
            os.environ["FREEHANDS_REGISTRY"] = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def repo(self, name="proj", files=("README.md",), commit=True):
        from freehands import gitops
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        gitops.git(path, "init", "-q", "-b", "main")
        for f in files:
            with open(os.path.join(path, f), "w") as fh:
                fh.write("x\n")
        if commit:
            gitops.git(path, "add", "-A")
            gitops.git(path, "-c", "user.name=u", "-c", "user.email=u@example.invalid", "-c", "commit.gpgsign=false",
                       "commit", "-q", "-m", "first")
        return path

    def test_a_repository_becomes_a_project_with_its_data_inside_and_excluded(self):
        from freehands import gitops
        path = self.repo()
        p = projects.open_folder(path)
        self.assertEqual((p["path"], p["exists"]), (os.path.realpath(path), True))
        self.assertTrue(os.path.exists(os.path.join(path, ".freehands", "freehands.db")))
        self.assertEqual(gitops.git(path, "status", "--porcelain"), "", "the project's data stays out of git status")
        self.assertEqual([x["id"] for x in projects.listing()], [p["id"]])
        self.assertEqual(projects.open_folder(path)["id"], p["id"], "opening it again reuses the project")
        self.assertEqual(len(projects.listing()), 1)

    def test_a_folder_inside_a_repository_opens_the_whole_repository(self):
        path = self.repo(files=("README.md",))
        os.makedirs(os.path.join(path, "src", "deep"))
        p = projects.open_folder(os.path.join(path, "src", "deep"))
        self.assertEqual(p["path"], os.path.realpath(path))

    def test_an_empty_folder_and_a_new_path_get_a_new_repository(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        self.assertTrue(projects.open_folder(empty)["exists"])
        fresh = os.path.join(self.tmp, "fresh")
        self.assertTrue(projects.open_folder(fresh)["exists"])
        self.assertTrue(os.path.exists(os.path.join(fresh, ".git")))

    def test_a_folder_with_files_but_no_repository_is_refused_and_left_alone(self):
        path = os.path.join(self.tmp, "plain")
        os.makedirs(path)
        with open(os.path.join(path, "notes.txt"), "w") as f:
            f.write("mine")
        with self.assertRaises(projects.FolderError) as caught:
            projects.open_folder(path)
        self.assertEqual(caught.exception.code, "not_git")
        self.assertEqual(sorted(os.listdir(path)), ["notes.txt"], "nothing was created or committed")

    def test_a_repository_without_commits_but_with_files_is_refused(self):
        path = self.repo(commit=False)
        with self.assertRaises(projects.FolderError) as caught:
            projects.open_folder(path)
        self.assertEqual(caught.exception.code, "no_commit")

    def test_a_detached_head_is_refused(self):
        from freehands import gitops
        path = self.repo()
        gitops.git(path, "checkout", "-q", "--detach")
        with self.assertRaises(projects.FolderError) as caught:
            projects.open_folder(path)
        self.assertEqual(caught.exception.code, "detached")

    def test_browse_lists_sub_folders_and_marks_repositories(self):
        path = self.repo()
        projects.open_folder(path)
        os.makedirs(os.path.join(self.tmp, "other"))
        info = projects.browse(self.tmp)
        names = {d["name"]: d for d in info["dirs"]}
        self.assertTrue(names["proj"]["git"] and names["proj"]["project"])
        self.assertFalse(names["other"]["git"])
        self.assertNotIn("registry", [n for n in names if n.startswith(".")])
        self.assertEqual(projects.browse(path)["parent"], os.path.dirname(os.path.abspath(path)))

    def test_forget_drops_the_project_but_keeps_its_files(self):
        path = self.repo()
        p = projects.open_folder(path)
        projects.forget(p["id"])
        self.assertEqual(projects.listing(), [])
        self.assertTrue(os.path.exists(os.path.join(path, ".freehands", "freehands.db")))


class ProjectsOverHttp(WebCase):
    def test_projects_and_folders_over_the_api(self):
        status, data = self.request("GET", "/api/projects")
        self.assertEqual(status, 200)
        self.assertEqual([p["id"] for p in data["projects"]], [self.pid])
        status, data = self.request("GET", "/api/fs?path=" + self.tmp)
        self.assertEqual(status, 200)
        self.assertIn("home", [d["name"] for d in data["dirs"]])
        fresh = os.path.join(self.tmp, "new-project")
        status, data = self.post("/api/projects", {"path": fresh})
        self.assertEqual(status, 200, data)
        other = data["project"]["id"]
        status, data = self.request("GET", f"/api/p/{other}/requirements")
        self.assertEqual((status, data["requirements"]), (200, []))
        self.assertEqual(self.post(f"/api/projects/{other}/forget", {})[0], 200)
        self.assertEqual(self.request("GET", f"/api/p/{other}/requirements")[0], 404)

    def test_a_refused_folder_says_why(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        open(os.path.join(plain, "a.txt"), "w").close()
        status, data = self.post("/api/projects", {"path": plain})
        self.assertEqual((status, data["code"]), (409, "not_git"))
        self.assertIn("git init", data["error"])

    def test_folder_listing_needs_a_local_host(self):
        self.assertEqual(self.request("GET", "/api/fs", host="evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/projects", body={"path": self.tmp}, host="evil.example")[0], 403)
