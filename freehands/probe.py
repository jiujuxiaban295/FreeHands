"""Connection probes: does each harness still work the way the adapters expect? (design R3, M4.5)

Each probe starts one real session through the same adapter and MCP server the scheduler uses, in
a throwaway home, with a fixed prompt of its own (not a role's prompt), and checks:

    start       the harness starts with the adapter's command line and the session ends cleanly
    tools       the `onto` MCP server is attached, its tool is called, and the name comes back
                without the harness's prefix (get_task, not mcp__onto__get_task)
    usage       the run report has input and output tokens
    resume      a nudge reaches the same harness session (codex exec resume, dsh --session-id,
                a second ACP prompt) and the agent answers it
    tmp         Codex only: as the reviewer, a test can write a temp file under its own TMPDIR,
                and the worktree stays as it was

    python3 -m freehands.probe [codex] [dsh] [agy] [acp:<command>]

Every probe calls a real model on your account. Measured on 2026-11-28: dsh about 23 000 input tokens,
agy about 36 000, Codex about 210 000 (two invocations and a shell command; most of it cache hits).
Exit code 0 when every probe passed, 1 when one failed, 5 when nothing failed but an account's usage
limit kept a probe from running (run it again when the limit comes back).
"""

from __future__ import annotations

import os
import shutil
import time
import subprocess
import sys
import tempfile

from . import adapters
from .adapters.base import Launch
from .home import init_home
from .scheduler import Paths
from .store import Store

SYS = ("scheduler", "system")
REQUIREMENT = "Probe: a function add(a, b) in calc.py that returns a + b."
# Which role each harness is probed in: the one it plays by default, so the tool list it sees is real.
ROLES = {"codex": ("reviewer", "review", "get_task"), "dsh": ("implementer", "implement", "get_task"),
         "agy": ("planner", "plan", "get_requirement")}
TMP_TEST = ("python3 -B -c \"import tempfile; f = tempfile.NamedTemporaryFile(prefix='fhprobe', delete=False); "
            "f.write(b'x'); f.close(); print('TMPFILE', f.name)\"")


def prompt(tool: str, tmp: bool) -> str:
    text = (f"This is a connection check, not real work. Call the `{tool}` tool of the `onto` MCP server exactly once "
            "and do not call any other tool of it.")
    if tmp:
        text += f" Then run this shell command once: {TMP_TEST}"
    return text + " Do not change any file. Then reply with exactly the word PROBE-OK and nothing else."


def home_for(spec: str, role: str, purpose: str) -> tuple[Store, Paths, str, str | None]:
    """A throwaway home with an empty repository, and the state the role reads in that purpose."""
    root = tempfile.mkdtemp(prefix="fh-probe-")
    store, repo, main = init_home(os.path.join(root, "home"), harness={role: spec})
    paths = Paths(os.path.join(root, "home"), repo)
    rid = store.act("human", "human", "submit_requirement", text=REQUIREMENT)["requirement_id"]
    if purpose == "plan":
        return store, paths, rid, None
    tid = store.act("planner", "planner", "create_task", requirement_id=rid, title="add", spec="Write add() in calc.py.",
                    files=["calc.py"], checks=["add(1, 2) returns 3.", "add(-1, 1) returns 0."])["task_id"]
    store.act("human", "human", "approve_plan", requirement_id=rid)
    store.act(*SYS, "start_work", task_id=tid)
    if purpose == "review":
        store.act("implementer", "implementer", "submit_change", task_id=tid, summary="add")
        sha = subprocess.run(["git", "-C", repo, "rev-parse", main], capture_output=True, text=True).stdout.strip()
        store.act(*SYS, "record_change", task_id=tid, sha=sha, author="probe")
    return store, paths, rid, tid


def probe(spec: str) -> list[tuple[str, bool, str]]:
    kind = spec.split(":")[0]
    role, purpose, tool = ROLES.get(kind, ("planner", "plan", "get_requirement"))
    store, paths, rid, tid = home_for(spec, role, purpose)
    root = os.path.dirname(paths.home)
    try:
        token = store.act(*SYS, "begin_session", requirement_id=rid, task_id=tid, agent=kind, role=role,
                          purpose=purpose, harness=spec)["token"]
        tmp = paths.tmp(token) if kind == "codex" else None
        env = None
        if tmp:
            os.makedirs(tmp)
            env = {**os.environ, "TMPDIR": tmp + "/"}
        cwd = paths.review
        before = sorted(os.listdir(cwd))
        launch = Launch(cwd=cwd, prompt=prompt(tool, bool(tmp)), mcp_env={"FREEHANDS_DB": paths.db,
                        "FREEHANDS_TOKEN": token}, role=role, purpose=purpose, writable=False,
                        raw_path=os.path.join(root, "raw.jsonl"), goal=lambda: False, max_nudges=1,
                        nudge="Reply with exactly the word PROBE-AGAIN and nothing else.", tmp_dir=tmp, env=env,
                        stall=300)
        run = adapters.run(spec, launch)
        store.act(*SYS, "end_session", requirement_id=rid, token=token, ok=run.ok, error=run.error)
        names = [name for name, _ in run.tools]
        if run.limited:  # nothing was checked: the account said no before the agent did anything
            when = time.strftime("%H:%M", time.localtime(run.resets_at)) if run.resets_at else "unknown"
            return [("limited", None, f"the account's usage limit ({run.limited}); comes back at {when}. "
                                      "Nothing was checked; run this probe again then")]
        results = [
            ("start", bool(run.session) and not run.limited,
             f"session {run.session}" + (f"; usage limit: {run.limit_text[:200]}" if run.limited else "")),
            ("tools", (tool, True) in run.tools, f"calls seen: {names or 'none'}"),
            ("usage", run.tokens_in > 0 and run.tokens_out > 0,
             f"{run.tokens_in:,} in ({run.tokens_cached:,} cached) / {run.tokens_out:,} out"),
            ("resume", run.nudges == 1 and "PROBE-AGAIN" in run.text, f"nudges {run.nudges}; text: {run.text[-120:]!r}"),
        ]
        if tmp:
            written = [f for f in os.listdir(tmp) if f.startswith("fhprobe")]
            results.append(("tmp", bool(written) and sorted(os.listdir(cwd)) == before,
                            f"files in its TMPDIR: {written}; worktree unchanged: {sorted(os.listdir(cwd)) == before}"))
        if run.error:
            results.append(("(notes)", True, run.error[-300:]))
        return results
    finally:
        store.close()
        shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    specs = (argv if argv is not None else sys.argv[1:]) or ["codex", "dsh", "agy"]
    failed = limited = 0
    for spec in specs:
        print(f"== {spec}", flush=True)
        try:
            results = probe(spec)
        except Exception as exc:  # a probe that cannot even start is a failed probe
            results = [("start", False, f"{type(exc).__name__}: {exc}")]
        for name, ok, detail in results:
            print(f"   {'ok  ' if ok else 'SKIP' if ok is None else 'FAIL'} {name:<8} {detail}")
            failed += ok is False
            limited += ok is None
    return 1 if failed else 5 if limited else 0


if __name__ == "__main__":
    raise SystemExit(main())
