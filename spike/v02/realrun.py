"""Shared by the real-harness probes: run sessions of real harnesses in threads, the 7.6 way.

Sessions are begun and ended in the main thread; each thread opens its own store connection for
on_spawn and the goal; a cancel flag ends them all on Ctrl-C (the adapter hooks are the same
monkeypatches as fixes.py). Every session writes its raw harness output under <home>/raw.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for p in (ROOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)
from freehands import adapters, cli, gitops, prompts  # noqa: E402
from freehands.adapters import base  # noqa: E402
from freehands.scheduler import SYS, Paths, proc_start, reviewer_launch  # noqa: E402
from freehands.store import Store  # noqa: E402
import fixes  # noqa: E402

fixes._patch_adapters()
_local = fixes._local
SPEC = {"planner": "agy", "implementer": "dsh", "reviewer": "codex"}
MODELS: dict[str, str] = {}  # role -> model, in the harness's own naming (exec_probe --model)
EFFORTS: dict[str, str] = {}  # role -> reasoning effort (exec_probe --effort; Codex)


def init_home(home: str, repo: str | None = None) -> Store:
    argv = ["--home", home, "init", "--planner", SPEC["planner"], "--implementer", SPEC["implementer"],
            "--reviewer", SPEC["reviewer"]] + (["--repo", repo] if repo else [])
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli.main(argv) == 0, "init failed"
    return Store(os.path.join(home, "freehands.db"))


def goal_for(own: Store, rid: str, tid: str | None, purpose: str):
    def reached() -> bool:
        if own._one("SELECT 1 FROM decisions WHERE requirement_id = ? AND status = 'open' AND "
                    "(task_id = ? OR task_id IS NULL)", rid, tid):
            return True
        if purpose == "plan":
            return own.requirement(rid)["status"] != "draft"
        task = own.task(tid)
        if purpose == "implement":
            return bool(task["pending_submission"]) or task["status"] not in ("in_progress", "rework")
        if purpose == "review":
            return task["status"] != "in_review"
        return False
    return reached


class Session:
    def __init__(self, label, rid, tid, role, purpose, cwd, writable, spec=None, prompt=None):
        self.label, self.rid, self.tid, self.role, self.purpose = label, rid, tid, role, purpose
        self.cwd, self.writable = cwd, writable
        self.spec = spec or SPEC[role]
        self.prompt = prompt or prompts.BY_PURPOSE[purpose]
        self.cancel = threading.Event()
        self.run: base.Run | None = None
        self.started = self.ended = 0.0
        self.token = None


class Runner:
    def __init__(self, home: str, store: Store, stall: float = 900, churn: float = 1800, reviewer_tmp: bool = False):
        """reviewer_tmp: give each reviewer session a temp directory of its own, as freehands' scheduler does
        since M4.5 (design 7.3). Off by default, so the replay variants that patch the sandbox stay as they were."""
        self.home, self.store, self.reviewer_tmp = home, store, reviewer_tmp
        self.db = os.path.join(home, "freehands.db")
        self.stall, self.churn = stall, churn
        self.live: list[Session] = []
        os.makedirs(os.path.join(home, "raw"), exist_ok=True)

    def start(self, s: Session) -> Session:
        begun = self.store.act(*SYS, "begin_session", requirement_id=s.rid, task_id=s.tid,
                               agent=s.spec.split(":")[0], role=s.role, purpose=s.purpose, harness=s.spec)
        s.token = begun["token"]
        # As the scheduler runs a reviewer: its own TMPDIR, and the OS sandbox for any harness but Codex.
        s.confine = reviewer_launch(Paths(self.home, self.store.config("repo")), s.spec, s.role, s.writable,
                                    s.token) if self.reviewer_tmp else {}
        s.tmp = s.confine.get("tmp_dir")
        if s.tmp:
            os.makedirs(s.tmp, exist_ok=True)

        def body():
            _local.cancel, _local.goal_errors = s.cancel, []
            own = Store(self.db)

            def on_spawn(pid):
                own.act(*SYS, "set_session_process", requirement_id=s.rid, token=s.token, pgid=pid,
                        proc_start=proc_start(pid))
            progress = (lambda: own.fingerprint(s.rid) + ("|" + gitops.tree_state(s.cwd) if s.writable else ""))
            launch = base.Launch(
                cwd=s.cwd, prompt=s.prompt, mcp_env={"FREEHANDS_DB": self.db, "FREEHANDS_TOKEN": s.token},
                role=s.role, purpose=s.purpose, writable=s.writable, on_spawn=on_spawn,
                raw_path=os.path.join(self.home, "raw", f"{s.label}-{s.token[:8]}.jsonl"),
                goal=goal_for(own, s.rid, s.tid, s.purpose), nudge=prompts.CONTINUE, max_nudges=2,
                stall=self.stall, churn=self.churn, progress=progress, model=MODELS.get(s.role),
                effort=EFFORTS.get(s.role), **s.confine)
            s.started = time.time()
            try:
                run = adapters.run(s.spec, launch)
            except Exception as failure:
                run = base.Run(s.spec, False, error=f"{type(failure).__name__}: {failure}")
            s.ended = time.time()
            for e in _local.goal_errors:
                run.note(e)
            if s.cancel.is_set():
                run.ok = False
                run.note("interrupted")
            s.run = run
            if s.tmp:
                gitops.remove_dir(s.tmp)
            own.close()
        s.thread = threading.Thread(target=body, name=s.label, daemon=True)
        s.thread.start()
        self.live.append(s)
        return s

    def finish(self, s: Session) -> dict:
        r = s.run
        return self.store.act(*SYS, "end_session", requirement_id=s.rid, token=s.token, ok=bool(r and r.ok),
                              harness_session=r.session if r else None, seconds=r.seconds if r else 0,
                              tokens_in=r.tokens_in if r else 0, tokens_cached=r.tokens_cached if r else 0,
                              tokens_out=r.tokens_out if r else 0, final_text=r.text if r else "",
                              error=r.error if r else "no run", limited=(r.limited or "") if r else "",
                              resets_at=r.resets_at if r else None, limit_text=r.limit_text if r else "")

    def wait(self, sessions: list[Session], on_done=None) -> None:
        """Wait for these sessions; end each in the main thread as it finishes; on_done(s) after each."""
        left = list(sessions)
        while left:
            for s in list(left):
                s.thread.join(timeout=0.2)
                if not s.thread.is_alive():
                    left.remove(s)
                    self.finish(s)
                    if on_done:
                        on_done(s)

    def cancel_all(self, *_):
        for s in self.live:
            s.cancel.set()

    def install_sigint(self) -> None:
        signal.signal(signal.SIGINT, self.cancel_all)
        signal.signal(signal.SIGTERM, self.cancel_all)


def describe(s: Session) -> dict:
    r = s.run
    return {"label": s.label, "harness": s.spec, "purpose": s.purpose, "ok": bool(r and r.ok),
            "seconds": round(r.seconds, 1) if r else 0, "start_offset": s.started,
            "tokens_in": r.tokens_in if r else 0, "tokens_cached": r.tokens_cached if r else 0,
            "tokens_out": r.tokens_out if r else 0, "nudges": r.nudges if r else 0,
            "onto_calls": r.onto_calls() if r else [], "error": (r.error if r else "")[:600],
            "limited": r.limited if r else None,
            "final_text": (r.text if r else "")[:300]}


def dump(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
