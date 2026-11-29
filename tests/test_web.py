"""The web page's server: the conversation rebuilt from the store, what the person can do at each
point, and that only this page, on this machine, can write to the store. Fake harness only."""

from __future__ import annotations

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
        self.assertIn("/static/app.js", body)
        for name in ("app.js", "app.css"):
            self.assertEqual(self.request("GET", f"/static/{name}")[0], 200)

    def test_files_outside_the_static_folder_are_not_served(self):
        for path in ("/static/../server.py", "/static/..%2fserver.py", "/static/../../store.py"):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_a_post_without_the_page_header_is_refused(self):
        status, _ = self.request("POST", "/api/requirements", body={"text": "x"}, headers={"X-FreeHands": ""})
        self.assertEqual(status, 403)
        self.assertEqual(Store(self.paths.db).requirements(), [], "nothing was written")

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

        self.assertEqual(self.post("/api/requirements/R-1/approve", {"add": ["错误信息要写明参数"], "drop": [],
                                                                     "edit": {}})[0], 200)
        self.wait_idle()
        d = self.detail()
        self.assertEqual(d["requirement"]["status"], "delivered")
        self.assertEqual(d["composer"]["mode"], "done")
        # The conversation has two voices only: the person and FreeHands. No agent, no session.
        self.assertEqual({i["who"] for i in d["items"]}, {"human", "freehands"})
        self.assertFalse(any("agent" in i for i in d["items"]), "which harness did what stays in the work log")
        kinds = [i["kind"] for i in d["items"]]
        for kind in ("requirement", "plan", "approval", "progress", "report"):
            self.assertIn(kind, kinds)
        plan = next(i for i in d["items"] if i["kind"] == "plan")
        self.assertIn("pager.py", plan["summary"], "the planner explains the plan to the person")
        approval = next(i for i in d["items"] if i["kind"] == "approval")
        self.assertEqual(approval["add"], ["错误信息要写明参数"])
        found = next(i for i in d["items"] if i["kind"] == "progress" and i.get("points"))
        self.assertIn("ValueError", found["points"][0], "progress names the unmet requirement in its own words")
        talk = [i for i in d["items"] if i["kind"] in ("progress", "ruling", "decision", "report")]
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

    def test_replan_note_is_kept_verbatim_and_the_planner_plans_again(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        note = "检查项太少，\n请把错误信息也列出来"
        self.assertEqual(self.post("/api/requirements/R-1/replan", {"note": note})[0], 200)
        self.wait_idle()
        items = self.detail()["items"]
        replan = next(i for i in items if i["kind"] == "replan")
        self.assertEqual(replan["text"], note)
        self.assertEqual([i["task"] for i in items if i["kind"] == "plan"], ["T-1", "T-2"])
        self.assertEqual(next(i for i in self.log() if i["kind"] == "replan")["voided"], ["T-1"])
        self.assertEqual(self.detail()["composer"]["task"], "T-2")


class Questions(WebCase):
    modes = {"FH_PLAN_MODE": "ask"}

    def test_a_question_then_its_answer(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        d = self.detail()
        self.assertEqual(d["composer"]["mode"], "answer")
        self.assertEqual(d["composer"]["decision"], "Q-1")
        self.assertFalse(d["composer"]["can_add_check"], "a question on the requirement cannot add a check")
        q = next(i for i in d["items"] if i["kind"] == "decision")
        self.assertEqual((q["who"], q["status"]), ("freehands", "open"), "the person is asked by FreeHands")
        self.assertEqual(next(i for i in self.log() if i["kind"] == "decision")["who"], "planner")

        status, data = self.post("/api/decisions/Q-1/answer", {"choice": 0, "note": "就用 ValueError", "check": ""})
        self.assertEqual(status, 200, data)
        self.wait_idle()
        items = self.detail()["items"]
        answer = next(i for i in items if i["kind"] == "answer")
        self.assertEqual((answer["choice"], answer["text"]), ("ValueError", "就用 ValueError"))
        self.assertEqual(self.detail()["composer"]["mode"], "approve")

    def test_answering_twice_is_refused(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        self.post("/api/decisions/Q-1/answer", {"choice": 0})
        status, data = self.post("/api/decisions/Q-1/answer", {"choice": 1})
        self.assertEqual(status, 409)
        self.assertIn("already answered", data["error"])


class Ordering(WebCase):
    modes = {"FH_REVIEW_MODE": "picky", "FH_RULING_MODE": "extend"}

    def test_a_question_the_rules_raise_comes_after_its_cause(self):
        self.post("/api/requirements", {"text": REQ})
        self.wait_idle()
        self.post("/api/requirements/R-1/approve", {})
        self.wait_idle(120)
        items = self.log()
        q = [n for n, i in enumerate(items) if i["kind"] == "decision"]
        self.assertTrue(q, "the round limit raised a question")
        before = items[q[-1] - 1]
        self.assertEqual((before["kind"], before["verdict"]), ("verdict", "request_changes"))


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


class ProgressData(WebCase):
    """The multi-part progress the page gets beside the conversation: plain words, no internal ids."""

    def make_plan(self, parts=PARTS):
        store = Store(self.paths.db)
        try:
            rid = store.act("human", "human", "submit_requirement", text="分几部分做。")["requirement_id"]
            made = store.act("planner", "planner", "create_plan", requirement_id=rid,
                             summary=PLAN_SUMMARY, tasks=list(parts))
            return rid, made["parts"]
        finally:
            store.close()

    def set_statuses(self, rid, statuses, requirement=None, integration=None):
        store = Store(self.paths.db)
        try:
            for tid, status in statuses.items():
                store.db.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))
            if requirement:
                store.db.execute("UPDATE requirements SET status = ? WHERE id = ?", (requirement, rid))
            if integration:
                store.db.execute("UPDATE tasks SET status = ? WHERE kind = 'integration' AND requirement_id = ?",
                                 (integration, rid))
        finally:
            store.close()

    def test_a_draft_and_a_v1_single_task_have_no_progress(self):
        store = Store(self.paths.db)
        try:
            draft = store.act("human", "human", "submit_requirement", text="还没拆计划。")["requirement_id"]
            single = store.act("human", "human", "submit_requirement", text="一个任务。")["requirement_id"]
            store.act("planner", "planner", "create_task", requirement_id=single, title="分页函数",
                      spec="Write pager.py.", files=["pager.py"],
                      checks=["pager.py exists.", "pager.py raises ValueError."])
        finally:
            store.close()
        self.assertIsNone(self.detail(draft)["progress"])
        self.assertIsNone(self.detail(single)["progress"], "v0.1's single task has no parts")

    def test_the_progress_of_a_plan_from_approval_to_delivery(self):
        rid, ids = self.make_plan()
        p = self.detail(rid)["progress"]
        self.assertEqual((p["total"], p["done"]), (3, 0))
        self.assertEqual([part["title"] for part in p["parts"]], ["数据和接口", "界面", "报告"])
        self.assertEqual([part["status"] for part in p["parts"]], ["todo", "todo", "todo"])
        self.assertEqual([part["review_first"] for part in p["parts"]], [True, False, False])
        self.assertEqual([part["after"] for part in p["parts"]], [[], ["数据和接口"], ["数据和接口", "界面"]])
        self.assertEqual([part["round"] for part in p["parts"]], [0, 0, 0])
        self.assertIsNone(p["integration"])
        self.assertEqual(set(p), {"total", "done", "parts", "integration"})
        self.assertEqual(set(p["parts"][0]), {"title", "status", "review_first", "after", "round"})

        # one part done, one waiting for the person, one still to start
        self.set_statuses(rid, {ids["base"]: "merged", ids["ui"]: "escalated"})
        p = self.detail(rid)["progress"]
        self.assertEqual((p["done"], [part["status"] for part in p["parts"]]), (1, ["merged", "escalated", "todo"]))

        store = Store(self.paths.db)
        try:
            store.act("human", "human", "approve_plan", requirement_id=rid)
            for tid in ids.values():
                store.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (tid,))
            store.act("system", "system", "create_integration", requirement_id=rid, sha="abc123")
        finally:
            store.close()
        p = self.detail(rid)["progress"]
        self.assertEqual(p["done"], 3)
        self.assertEqual(p["integration"], {"title": "整体检查", "status": "in_review", "round": 0,
                                            "round_limit": ROUND_LIMIT})

        self.set_statuses(rid, {}, requirement="delivered", integration="merged")
        p = self.detail(rid)["progress"]
        self.assertEqual(p["integration"]["status"], "merged")
        self.assertEqual(set(p["integration"]), {"title", "status", "round", "round_limit"})

    def test_progress_names_no_internal_ids_or_session_tokens(self):
        rid, _ = self.make_plan()
        raw = json.dumps(self.detail(rid)["progress"], ensure_ascii=False)
        self.assertNotRegex(raw, r"\b[TCD]-\d")
        self.assertNotIn("T-", raw)
        store = Store(self.paths.db)
        try:
            tokens = [session["token"] for session in store.sessions()]
        finally:
            store.close()
        for token in tokens:
            self.assertNotIn(token, raw)


class WorkbenchAssets(WebCase):
    """The page is one local workbench, warm and editorial, and nothing fetched from elsewhere."""

    def fetch(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{self.port}"})
        response = conn.getresponse()
        body = response.read().decode()
        result = (response.status, response.getheader("Content-Type"),
                  response.getheader("Content-Security-Policy"), body)
        conn.close()
        return result

    def test_the_page_has_the_workbench_shell_and_no_inline_style(self):
        status, _, csp, body = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertEqual(csp, "default-src 'self'; style-src 'self'; script-src 'self'")
        for marker in ('id="theme-toggle"', 'id="progress-bar"', 'id="drawer"', 'id="drawer-close"',
                       'id="drawer-items"'):
            self.assertIn(marker, body)
        self.assertNotIn("<style", body.lower())
        self.assertNotIn("style=", body)
        self.assertNotIn("http://", body)
        self.assertNotIn("https://", body)

    def test_the_page_links_the_tab_icon_and_draws_the_closed_loop_logo(self):
        status, kind, _, body = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", kind)
        self.assertIn('<link rel="icon" type="image/svg+xml" href="/static/logo.svg">', body)
        self.assertRegex(body, r'<svg[^>]*viewBox="0 0 48 48"')
        self.assertIn('id="brand-mark"', body)
        for path in LOGO_PATHS:
            self.assertIn(f'<path d="{path}"', body)
        for cls in ("logo-plan", "logo-impl", "logo-review", "logo-check"):
            self.assertIn(f'class="{cls}"', body)
        self.assertNotIn("xmlns", body, "HTML5 already puts an inline <svg> in the SVG namespace")
        self.assertNotIn("<style", body.lower())
        self.assertNotIn("style=", body)
        self.assertNotIn("http://", body)
        self.assertNotIn("https://", body)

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

    def test_the_css_is_one_local_dark_first_workbench(self):
        status, body = self.request("GET", "/static/app.css")
        self.assertEqual(status, 200)
        for marker in (":root", '[data-theme="light"]', ".status-badge", ".progress-bar", ".drawer", "1100px", "760px"):
            self.assertIn(marker, body)
        self.assertNotIn("http://", body)
        self.assertNotIn("https://", body)

    def test_the_css_carries_warm_editorial_type_and_the_two_theme_logo_inks(self):
        _, body = self.request("GET", "/static/app.css")
        self.assertRegex(body, r"--serif:[^;]*serif;")
        self.assertRegex(body, r"font:\s*400\s+0\.9375rem/1\.7\s+var\(--sans\)")
        for selector in (".brand .word", ".thread-head h1", ".empty h2", ".plan h3", ".plan h4",
                         ".md .md-h", ".drawer-title", ".picker h2"):
            self.assertRegex(body, rf"{re.escape(selector)}[^{{]*\{{[^}}]*font-family:\s*var\(--serif\)")
        dark, rest = body.split(':root[data-theme="light"]', 1)
        light = rest.split("}", 1)[0]
        for ink in DARK_LOGO_INKS:
            self.assertIn(ink, dark)
        for ink in LIGHT_LOGO_INKS:
            self.assertIn(ink, light)
        self.assertIn("--bg-canvas: #161412;", dark)
        self.assertIn("--bg-surface: #221f1b;", dark)
        self.assertIn("--slip-bg: #25211b;", dark)
        self.assertIn("--bg-canvas: #f8f5ef;", light)
        self.assertIn("--bg-surface: #fdfbf7;", light)
        self.assertIn("--slip-bg: #f2ece0;", light)
        self.assertNotIn("linear-gradient", body, "the old three-bar mark is gone")
        for token, rule in (("logo-plan", "--logo-plan"), ("logo-impl", "--logo-impl"),
                            ("logo-review", "--logo-review"), ("logo-check", "--logo-check")):
            self.assertRegex(body, rf"\.mark \.{token}\s*\{{\s*stroke:\s*var\({rule}\);\s*\}}")

    def test_the_conversation_and_composer_keep_their_rows_without_a_progress_bar(self):
        """The progress bar is hidden for drafts and single-task requirements; the scroller must
        still take the flexible row and the composer must stay on the last row."""
        status, body = self.request("GET", "/static/app.css")
        self.assertEqual(status, 200)
        self.assertRegex(body, r'grid-template-areas:\s*"head"\s*"progress"\s*"talk"\s*"composer"')
        for selector, area in ((".thread-head", "head"), (".progress-bar", "progress"),
                               (".scroller", "talk"), (".composer", "composer")):
            self.assertRegex(body, rf"{re.escape(selector)}\s*\{{[^}}]*grid-area:\s*{area};")

    def test_the_script_wires_theme_progress_and_a_drawer(self):
        status, body = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        for marker in ("freehands-theme", "progress-bar", "drawer", "theme-toggle"):
            self.assertIn(marker, body)
        self.assertNotIn("http://", body)
        self.assertNotIn("https://", body)
        self.assertNotIn('setAttribute("style"', body)
        self.assertNotIn(".style.", body)

    def test_the_script_clones_the_closed_loop_logo_for_freehands_turns(self):
        _, body = self.request("GET", "/static/app.js")
        self.assertIn("function logoMark()", body)
        self.assertIn('document.getElementById("brand-mark").cloneNode(true)', body)
        self.assertIn('removeAttribute("id")', body)
        self.assertIn("logoMark()", body)
        self.assertNotIn('h("span", { class: "mark" })', body, "the three-bar placeholder is gone")
        self.assertNotIn("innerHTML", body, "every dynamic string still goes in through textContent")
        self.assertNotIn("http://", body)
        self.assertNotIn("https://", body)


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
