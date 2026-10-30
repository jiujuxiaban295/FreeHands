"""A local web page for talking to FreeHands: standard library only, bound to 127.0.0.1.

What a person types goes into the store through the same actions as the command line, as typed.
After each of their actions the scheduler runs in a background thread until the work is done or
waits for them again; the page polls for the result.

    GET  /                               the page
    GET  /api/requirements               the list, and whether the scheduler is running
    GET  /api/requirements/R-1           one requirement's conversation and what the person can do
    POST /api/requirements               {text}                       a new requirement
    POST /api/requirements/R-1/approve   {add, drop, edit}            approve the plan
    POST /api/requirements/R-1/replan    {note}                       send the plan back
    POST /api/decisions/Q-1/answer       {choice, note, check}        answer a question
    POST /api/run                                                     drive the work now

Every POST must carry the header `X-FreeHands: 1` and a JSON body, and every request a local Host
header, so another site open in the same browser cannot drive it.
"""

from __future__ import annotations

import collections
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from ..scheduler import BUSY, Paths, Scheduler
from ..store import RuleError, Store
from . import timeline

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
        self.last_code: int | None = None
        self.error = ""

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def kick(self, force: bool = False) -> None:
        if not (self.autorun or force):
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
            try:
                store = Store(self.paths.db)
                paths = Paths(self.paths.home)
                paths.repo = store.config("repo")
                self.last_code = Scheduler(store, paths, out=self.out).run()
                self.error = "另一个调度器正在这个目录上运行（比如命令行里的 freehands run）。" \
                    if self.last_code == BUSY else ""
                store.close()
            except Exception as failure:  # shown on the page; the server keeps serving
                self.error = f"{type(failure).__name__}: {failure}"
                self.out.write(self.error)
            with self.lock:
                if not self.again:
                    return
                self.again = False


def make_handler(paths: Paths, runner: Runner):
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

        def _store(self) -> Store:
            return Store(paths.db)

        # --- GET ----------------------------------------------------------------------------

        def do_GET(self):
            if not self._local():
                return self._json(403, {"error": "local requests only"})
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            store = self._store()
            try:
                if path == "/api/requirements":
                    return self._json(200, {"requirements": timeline.summary(store), "running": runner.running,
                                            "error": runner.error, "log": runner.out.tail()})
                m = re.fullmatch(r"/api/requirements/(R-\d+)", path)
                if m:
                    rid = m.group(1)
                    req = store.requirement(rid)
                    return self._json(200, {"requirement": {"id": rid, "text": req["text"], "status": req["status"],
                                                            "report": req["report"]},
                                            "items": timeline.conversation(store, rid),
                                            "log": timeline.timeline(store, rid) if "log=1" in self.path else None,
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
            store = self._store()
            try:
                body = self._body()
                if path == "/api/requirements":
                    result = store.act(*HUMAN, "submit_requirement", text=body.get("text", ""))
                elif m := re.fullmatch(r"/api/requirements/(R-\d+)/approve", path):
                    result = store.act(*HUMAN, "approve_plan", requirement_id=m.group(1), add=body.get("add") or [],
                                       drop=body.get("drop") or [], edit=body.get("edit") or {})
                elif m := re.fullmatch(r"/api/requirements/(R-\d+)/replan", path):
                    result = store.act(*HUMAN, "replan", requirement_id=m.group(1), note=body.get("note", ""))
                elif m := re.fullmatch(r"/api/decisions/(Q-\d+)/answer", path):
                    result = store.act(*HUMAN, "answer_decision", decision_id=m.group(1), choice=body.get("choice"),
                                       note=body.get("note") or "", new_check=body.get("check") or "")
                elif path == "/api/run":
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


def serve(home: str, port: int = 8765, autorun: bool = True) -> None:
    paths = Paths(home)
    if not os.path.exists(paths.db):
        raise SystemExit(f"no FreeHands home at {paths.home}; run `freehands init` first")
    runner = Runner(paths, autorun)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(paths, runner))
    print(f"FreeHands is at http://127.0.0.1:{httpd.server_address[1]}/  (Ctrl-C to stop)", flush=True)
    if autorun:
        runner.kick()  # carry on with whatever was waiting to run
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
