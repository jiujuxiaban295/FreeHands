"""The terminal page's link to FreeHands: one JSON object per line over standard input and output.

The terminal page (`tui/`, Node) owns the screen. It starts this process (`freehands --home H gateway`) and
talks to it over pipes, the way Hermes's terminal page talks to its Python side:

    page -> gateway   {"id": 1, "method": "submit", "params": {"text": "..."}}
    gateway -> page   {"type": "result", "id": 1, "result": {...}}     or  {"type": "result", "id": 1, "error": "..."}
    gateway -> page   {"type": "state", "state": {...}}                 whenever what the page shows has changed

What a person types goes into the store through the same actions as the command line, as typed. After each
action the project's scheduler runs in a background thread (runner.py) until the work is done or waits for the
person again. Nothing else may write to standard output: it is moved to standard error at the start, so a
stray print, or a harness started by the scheduler, cannot break the protocol.

Methods:
    select   {rid}                    show this requirement (null: a new one)
    submit   {text}                   a new requirement; it becomes the one shown
    say      {text}                   the person's turn in the conversation before the plan is approved; said
                                      while a plan waits, it voids that plan and the planner writes a new one
    start    {}                       "stop asking, plan with what you have" (design 5.13)
    approve  {}                       approve the plan as it is shown
    answer   {decision, choice, note} answer a question; choice null: the person's own words in `note`
    reply    {text}                   the person's words on a delivery; the planner judges them
    log      {on}                     include the work log in the state, or stop
    run      {}                       drive the work now
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading

from . import timeline
from .runner import Runner
from .scheduler import Paths
from .store import RuleError, Store, TERMINAL_REQUIREMENT

HUMAN = ("human", "human")


class Gateway:
    """The state the page shows, and the person's actions on it. Usable without the pipes (tests)."""

    def __init__(self, home: str, autorun: bool = True):
        self.paths = Paths(home)
        if not os.path.exists(self.paths.db):
            raise SystemExit(f"no FreeHands home at {self.paths.home}")
        store = Store(self.paths.db)
        try:
            self.repo = store.config("repo") or ""
            newest = next(iter(reversed(store.requirements())), None)
        finally:
            store.close()
        # Open on the newest requirement while it is still going; once it is finished, on a new one.
        self.selected = newest["id"] if newest and newest["status"] not in TERMINAL_REQUIREMENT else None
        self.log_on = False
        self.runner = Runner(self.paths, autorun)
        self.runner.kick()  # carry on with whatever was waiting to run

    # --- what the page shows ----------------------------------------------------------------------

    def state(self) -> dict:
        store = Store(self.paths.db)
        try:
            rid = self.selected
            if rid and not any(r["id"] == rid for r in store.requirements()):
                rid = self.selected = None
            detail = None
            if rid:
                req = store.requirement(rid)
                detail = {"requirement": {"id": rid, "text": req["text"], "status": req["status"]},
                          "items": timeline.conversation(store, rid, auto=self.runner.resume_at),
                          "log": timeline.timeline(store, rid) if self.log_on else None}
            return {"project": {"name": os.path.basename(self.repo.rstrip("/")) or self.repo, "path": self.repo},
                    "requirements": timeline.summary(store), "selected": rid, "detail": detail,
                    "composer": timeline.composer(store, rid, self.runner.running),
                    "running": self.runner.running, "error": self.runner.error}
        finally:
            store.close()

    # --- what the person does ---------------------------------------------------------------------

    def call(self, method: str, params: dict) -> dict:
        if method == "select":
            rid = params.get("rid")
            self.selected = rid if isinstance(rid, str) and rid else None
            return {"selected": self.selected}
        if method == "log":
            self.log_on = bool(params.get("on"))
            return {"log": self.log_on}
        if method == "run":
            self.runner.kick(force=True)
            return {"running": True}
        store = Store(self.paths.db)
        try:
            result = self._act(store, method, params)
        finally:
            store.close()
        self.runner.kick()
        return result

    def _act(self, store: Store, method: str, p: dict) -> dict:
        rid = self.selected
        if method == "submit":
            result = store.act(*HUMAN, "submit_requirement", text=_text(p, "text"), research=p.get("research") is True)
            self.selected = result["requirement_id"]
            return result
        if method == "answer":
            choice = p.get("choice")
            return store.act(*HUMAN, "answer_decision", decision_id=_text(p, "decision"),
                             choice=choice if isinstance(choice, int) and not isinstance(choice, bool) else None,
                             note=_text(p, "note"))
        if rid is None:
            raise RuleError("no requirement is shown")
        if method == "approve":
            return store.act(*HUMAN, "approve_plan", requirement_id=rid)
        if method == "say":
            return store.act(*HUMAN, "say", requirement_id=rid, text=_text(p, "text"))
        if method == "start":
            return store.act(*HUMAN, "start", requirement_id=rid)
        if method == "reply":
            return store.act(*HUMAN, "reply_delivery", requirement_id=rid, text=_text(p, "text"))
        raise RuleError(f"unknown method {method}")


def _text(params: dict, key: str) -> str:
    value = params.get(key, "")
    if not isinstance(value, str):
        raise RuleError(f"`{key}` must be text")
    return value


# --- the pipes ------------------------------------------------------------------------------------

def serve(home: str, autorun: bool = True, interval: float = 0.5) -> int:
    # Standard output is the protocol's alone: keep a private handle on it, and send fd 1 to standard error.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    lock = threading.Lock()
    done = threading.Event()

    def send(message: dict) -> None:
        line = json.dumps(message, ensure_ascii=False, default=str)
        with lock:
            try:
                out.write(line + "\n")
                out.flush()
            except (BrokenPipeError, ValueError):
                done.set()

    gateway = Gateway(home, autorun)
    last = [None]

    def push(force: bool = False) -> None:
        try:
            state = gateway.state()
        except Exception as failure:  # a busy database, say: try again on the next tick
            print(f"gateway: state failed: {type(failure).__name__}: {failure}", file=sys.stderr)
            return
        text = json.dumps(state, ensure_ascii=False, default=str, sort_keys=True)
        if force or text != last[0]:
            last[0] = text
            send({"type": "state", "state": state})

    def ticker() -> None:
        while not done.wait(interval):
            push()

    def reader() -> None:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
                rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
                if not isinstance(method, str) or not isinstance(params, dict):
                    raise ValueError("expected {id, method, params}")
            except (ValueError, AttributeError) as bad:
                send({"type": "result", "id": None, "error": f"bad request: {bad}"})
                continue
            try:
                send({"type": "result", "id": rid, "result": gateway.call(method, params)})
            except RuleError as refusal:
                send({"type": "result", "id": rid, "error": str(refusal)})
            except Exception as failure:
                send({"type": "result", "id": rid, "error": f"{type(failure).__name__}: {failure}"})
            push()
        done.set()  # the page has gone

    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C belongs to the page, which asks before quitting
    push(force=True)
    threading.Thread(target=ticker, daemon=True).start()
    threading.Thread(target=reader, daemon=True).start()
    while not done.wait(1.0):  # a timed wait, so a signal is handled promptly
        pass
    gateway.runner.close()  # every running session winds down first; the work goes on at the next start
    return 0
