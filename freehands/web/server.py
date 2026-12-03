"""A local web page for talking to FreeHands: standard library only, bound to 127.0.0.1.

The page works on project folders, the way an editor opens folders (see projects.py). What a
person types goes into that project's store through the same actions as the command line, as
typed. After each of their actions the project's scheduler runs in a background thread until
the work is done or waits for them again; the page polls for the result.

    GET  /                                        the page
    GET  /api/projects                            recently opened projects
    POST /api/projects              {path}        open a folder as a project
    POST /api/projects/P/forget                   drop a project from the list (its files stay)
    GET  /api/fs?path=...                         sub-folders, for the folder picker
    GET  /api/p/P/requirements                    the project's requirements, and whether it is working
    GET  /api/p/P/requirements/R-1[?log=1]        one requirement's conversation (and the work log)
    POST /api/p/P/requirements      {text}        a new requirement
    POST /api/p/P/requirements/R-1/say            {text}    the person's turn in the conversation
    POST /api/p/P/requirements/R-1/start                    "stop asking, plan with what you have"
    POST /api/p/P/requirements/R-1/approve                  approve the plan as it is shown
    POST /api/p/P/requirements/R-1/accept         {note}    accept what was delivered
    POST /api/p/P/requirements/R-1/rework         {note}    send a delivery back, saying what is wrong
    POST /api/p/P/decisions/Q-1/answer            {choice, note, check}
    POST /api/p/P/run                             drive the work now

Every POST must carry the header `X-FreeHands: 1` and a JSON body, every GET under /api/ the same header,
and every request a local Host header, so another site open in the same browser cannot drive it or read the
folder listing. The header on GET also keeps out a fetcher running on this machine that a web page steers
(a researcher's web fetch, design 5.11): it asks for URLs, it does not set headers.
"""

from __future__ import annotations

import collections
import json
import os
import re
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from ..scheduler import BUSY, QUOTA, WAITING, Paths, Scheduler
from ..store import RuleError, Store
from . import projects, timeline

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml"}
HUMAN = ("human", "human")


class Lines:
    """A file-like sink for the scheduler's output that keeps the last lines for the page."""

    def __init__(self, limit: int = 300):
        self.lines: collections.deque[str] = collections.deque(maxlen=limit)
        self.lock = threading.Lock()

    def write(self, text: str) -> None:
        with self.lock:
            for line in text.splitlines():
                if line.strip():
                    self.lines.append(line)

    def flush(self) -> None:
        pass

    def tail(self, n: int = 40) -> list[str]:
        with self.lock:
            return list(self.lines)[-n:]


class Runner:
    """Runs the scheduler in one background thread. A kick while it runs makes it run once more
    afterwards, so a person's action is never missed."""

    def __init__(self, paths: Paths, autorun: bool = True):
        self.paths, self.autorun = paths, autorun
        self.out = Lines()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.again = False
        self.closing = False
        self.last_code: int | None = None
        self.error = ""
        self.timer: threading.Timer | None = None
        self.scheduler: Scheduler | None = None  # the one running now, so a shutdown can stop it
        self.resume_at: float | None = None  # when the scheduler starts again by itself, after a usage limit
        self.failures = 0  # runs in a row that raised; the next try waits longer each time
        self.retry: threading.Timer | None = None

    RETRY_FIRST, RETRY_MAX = 5.0, 300.0

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def kick(self, force: bool = False) -> None:
        if not (self.autorun or force) or self.closing:
            return
        with self.lock:
            if self.running:
                self.again = True
                return
            self.again = False
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def _loop(self) -> None:
        while True:
            store = None
            try:
                store = Store(self.paths.db)
                paths = Paths(self.paths.home)
                paths.repo = store.config("repo")
                self.scheduler = Scheduler(store, paths, out=self.out)
                if self.closing:
                    return
                self.last_code = self.scheduler.run()
                with self.lock:
                    self.failures = 0
                    if self.retry:
                        self.retry.cancel()
                        self.retry = None
                self.error = "另一个调度器正在这个目录上运行（比如命令行里的 freehands run）。" \
                    if self.last_code == BUSY else ""
                # Work that only waits for an account's usage limit goes on by itself when it comes back, even
                # while something else waits for the person (design 8.6). Never after Ctrl-C or SIGTERM.
                self._resume_later(store.next_resume() if self.last_code in (WAITING, QUOTA) else None)
            except Exception as failure:  # shown on the page; the server keeps serving
                if not self.closing:
                    self.error = f"{type(failure).__name__}: {failure}"
                    self.out.write(self.error)
                    # Try again by itself: a failure can pass (a busy database, an upgrade raced by another
                    # thread), and the page would otherwise show it until the person happened to act.
                    self._retry_later()
            finally:
                self.scheduler = None
                if store is not None:
                    store.close()
            with self.lock:
                if not self.again or self.closing:
                    return
                self.again = False

    def close(self, timeout: float = 30.0) -> None:
        """Stop the scheduler this runner is running, and wait for its sessions to wind down (design 7.6:
        every harness stops on its cancel flag before the process exits)."""
        self.closing = True
        if self.timer:
            self.timer.cancel()
        if self.retry:
            self.retry.cancel()
        if self.scheduler:
            self.scheduler.stop.set()
        if self.thread:
            self.thread.join(timeout)


    def _resume_later(self, when: float | None) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
            self.timer, self.resume_at = None, when if self.autorun else None
            if self.resume_at:
                self.timer = threading.Timer(max(1.0, self.resume_at - time.time() + 1), self.kick)
                self.timer.daemon = True
                self.timer.start()

    def _retry_later(self) -> None:
        if not self.autorun:
            return
        with self.lock:
            self.failures += 1
            if self.retry:
                self.retry.cancel()
            delay = min(self.RETRY_MAX, self.RETRY_FIRST * 2 ** (self.failures - 1))
            self.retry = threading.Timer(delay, self.kick)
            self.retry.daemon = True
            self.retry.start()


class Projects:
    """The open projects: each has its own home, store and scheduler thread."""

    def __init__(self, autorun: bool = True):
        self.autorun = autorun
        self.runners: dict[str, Runner] = {}
        self.lock = threading.Lock()

    def get(self, pid: str) -> tuple[Paths, Runner] | None:
        entry = next((p for p in projects.listing() if p["id"] == pid), None)
        if entry is None or not entry["exists"]:
            return None
        with self.lock:
            if pid not in self.runners:
                paths = Paths(entry["home"])
                self.runners[pid] = Runner(paths, self.autorun)
                self.runners[pid].kick()  # carry on with whatever was waiting to run
            runner = self.runners[pid]
        return runner.paths, runner

    def running(self, pid: str) -> bool:
        return bool(self.runners.get(pid) and self.runners[pid].running)

    def close(self) -> None:
        with self.lock:
            runners = list(self.runners.values())
        for runner in runners:
            runner.close()


def make_handler(open_projects: Projects):
    class Handler(BaseHTTPRequestHandler):
        server_version = "FreeHands"

        def log_message(self, *_):  # quiet
            pass

        # --- plumbing -----------------------------------------------------------------------

        def _local(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            return host in ("127.0.0.1", "localhost", "::1")

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, 1_000_000)) if length else b"{}"
            data = json.loads(raw or b"{}")
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
            return data

        def _project(self, pid: str):
            found = open_projects.get(pid)
            if found is None:
                self._json(404, {"error": "这个项目不在列表里了，或者它的文件夹被移走了"})
            return found

        # --- GET ----------------------------------------------------------------------------

        def do_GET(self):
            if not self._local():
                return self._json(403, {"error": "local requests only"})
            url = urlparse(self.path)
            path = url.path
            if path.startswith("/api/") and self.headers.get("X-FreeHands") != "1":
                return self._json(403, {"error": "requests to the API come from the FreeHands page"})
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/api/projects":
                items = projects.listing()
                for p in items:
                    p["running"] = open_projects.running(p["id"])
                return self._json(200, {"projects": items})
            if path == "/api/fs":
                try:
                    return self._json(200, projects.browse(parse_qs(url.query).get("path", [None])[0]))
                except projects.FolderError as problem:
                    return self._json(400, {"error": str(problem)})
            m = re.fullmatch(r"/api/p/([0-9a-f]{10})(/.*)", path)
            if not m:
                return self._json(404, {"error": "no such page"})
            found = self._project(m.group(1))
            if found is None:
                return None
            paths, runner = found
            rest = m.group(2)
            store = Store(paths.db)
            try:
                if rest == "/requirements":
                    return self._json(200, {"requirements": timeline.summary(store), "running": runner.running,
                                            "error": runner.error, "log": runner.out.tail()})
                m2 = re.fullmatch(r"/requirements/(R-\d+)", rest)
                if m2:
                    rid = m2.group(1)
                    req = store.requirement(rid)
                    log = "log=1" in url.query
                    return self._json(200, {"requirement": {"id": rid, "text": req["text"], "status": req["status"],
                                                            "report": req["report"]},
                                            "items": timeline.conversation(store, rid, auto=runner.resume_at),
                                            "log": timeline.timeline(store, rid) if log else None,
                                            "composer": timeline.composer(store, rid, runner.running),
                                            "running": runner.running, "error": runner.error})
                return self._json(404, {"error": "no such page"})
            except RuleError as refusal:
                return self._json(404, {"error": str(refusal)})
            finally:
                store.close()

        def _static(self, name: str) -> None:
            full = os.path.realpath(os.path.join(STATIC, name))
            if not full.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(full):
                return self._json(404, {"error": "no such file"})
            with open(full, "rb") as f:
                self._send(200, f.read(), TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))

        # --- POST: a person's words, into the store as typed ---------------------------------

        def do_POST(self):
            if not self._local() or self.headers.get("X-FreeHands") != "1" or \
                    "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._json(403, {"error": "requests from this page only"})
            path = urlparse(self.path).path
            try:
                body = self._body()
            except (ValueError, TypeError) as bad:
                return self._json(400, {"error": f"bad request: {bad}"})
            if path == "/api/projects":
                try:
                    project = projects.open_folder(body.get("path") if isinstance(body.get("path"), str) else "")
                except projects.FolderError as problem:
                    return self._json(409, {"error": str(problem), "code": problem.code})
                return self._json(200, {"project": project})
            m = re.fullmatch(r"/api/projects/([0-9a-f]{10})/forget", path)
            if m:
                projects.forget(m.group(1))
                return self._json(200, {"forgotten": m.group(1)})
            m = re.fullmatch(r"/api/p/([0-9a-f]{10})(/.*)", path)
            if not m:
                return self._json(404, {"error": "no such action"})
            found = self._project(m.group(1))
            if found is None:
                return None
            paths, runner = found
            rest = m.group(2)
            store = Store(paths.db)
            try:
                if rest == "/requirements":
                    result = store.act(*HUMAN, "submit_requirement", text=body.get("text", ""),
                                       research=body.get("research") is True)
                elif m2 := re.fullmatch(r"/requirements/(R-\d+)/approve", rest):
                    if any(body.get(key) for key in ("add", "drop", "edit", "add_to")):
                        # Said plainly rather than dropped in silence: words sent this way would be lost.
                        return self._json(400, {"error": "批准时不能再加、删或改要求了：把想说的话作为一轮对话发出来"
                                                         "（say），FreeHands 会据此重新写计划。"})
                    result = store.act(*HUMAN, "approve_plan", requirement_id=m2.group(1))
                elif m2 := re.fullmatch(r"/requirements/(R-\d+)/say", rest):
                    result = store.act(*HUMAN, "say", requirement_id=m2.group(1), text=body.get("text", ""))
                elif m2 := re.fullmatch(r"/requirements/(R-\d+)/start", rest):
                    result = store.act(*HUMAN, "start", requirement_id=m2.group(1))
                elif m2 := re.fullmatch(r"/requirements/(R-\d+)/accept", rest):
                    result = store.act(*HUMAN, "accept_delivery", requirement_id=m2.group(1), note=body.get("note") or "")
                elif m2 := re.fullmatch(r"/requirements/(R-\d+)/rework", rest):
                    result = store.act(*HUMAN, "send_back", requirement_id=m2.group(1), text=body.get("note", ""))
                elif m2 := re.fullmatch(r"/decisions/(Q-\d+)/answer", rest):
                    result = store.act(*HUMAN, "answer_decision", decision_id=m2.group(1), choice=body.get("choice"),
                                       note=body.get("note") or "", new_check=body.get("check") or "")
                elif rest == "/run":
                    runner.kick(force=True)
                    return self._json(200, {"running": True})
                else:
                    return self._json(404, {"error": "no such action"})
            except RuleError as refusal:
                return self._json(409, {"error": str(refusal)})
            except (ValueError, TypeError) as bad:
                return self._json(400, {"error": f"bad request: {bad}"})
            finally:
                store.close()
            runner.kick()
            return self._json(200, {"result": result, "running": runner.running})

    return Handler


def serve(home: str | None = None, port: int = 8765, autorun: bool = True) -> None:
    """Serve the page. With `home`, that project is opened (and remembered) first."""
    if home:
        paths = Paths(home)
        if not os.path.exists(paths.db):
            raise SystemExit(f"no FreeHands home at {paths.home}; run `freehands init` first")
        store = Store(paths.db)
        projects.remember_home(paths.home, store.config("repo"))
        store.close()
    open_projects = Projects(autorun)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(open_projects))
    print(f"FreeHands is at http://127.0.0.1:{httpd.server_address[1]}/  (Ctrl-C to stop)", flush=True)
    def stop(_signum, _frame):  # SIGTERM takes the same way out as Ctrl-C
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("stopping: every running session winds down first", flush=True)
    finally:
        httpd.server_close()
        open_projects.close()
