"""What every adapter shares: the normalized run report, starting a harness in its own process
group so the scheduler can record it and kill it whole, and the rule for when a session is over.

When a session is over. A reply is not the end: an agent often answers, waits for something it
started in the background, and answers again with the result. The end is the session's goal
being reached in the store (the scheduler passes `Launch.goal`: for an implementer, a submitted
change or a question to a person; for a reviewer, a verdict; and so on), or the time running out.
So when a harness's turn ends without the goal:

    1. if processes the agent started are still running, wait for them (they are not killed);
    2. once they are done, tell the agent so in the same session (`Launch.nudge`, fixed text),
       and let it carry on, at most `max_nudges` times;
    3. once the goal is reached, nudge no more, but let the turn that reached it end by itself:
       an agent that submitted and is still running its tests or tidying up is not cut off. Only
       the session's timeout stops a turn.
    4. when the session is over, kill everything it started.

"Everything it started" is tracked as a family tree, not a process group: harnesses run their
shells detached (dsh's bash sessions call setsid), so their work lives in other groups and
sessions. While the session runs, the process table is read every POLL_S seconds and every
descendant of the harness is recorded with its start time; an orphan is still recognised after
its parent dies and it is re-parented, and a recorded pid that now belongs to a later process
(different start time) is never touched.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(PACKAGE, "mcp_server.py")
DEFAULT_TIMEOUT_S = 900
IDLE_S = 5  # for an agent that stays alive (ACP): this long with no output and no background work = idle
MAX_NUDGES = 2
BACKGROUND_WAIT_S = 600  # the longest wait for background work after one turn (within the session's timeout)
POLL_S = 0.5


@dataclass
class Run:
    """One harness session, the same shape whatever harness ran it."""
    harness: str
    ok: bool = False
    text: str = ""
    session: str | None = None
    seconds: float = 0.0
    tokens_in: int = 0  # all input tokens, cache hits included
    tokens_cached: int = 0  # of which served from the provider's prompt cache, where it says so
    tokens_out: int = 0
    tools: list[tuple[str, bool]] = field(default_factory=list)  # (bare tool name, succeeded)
    error: str = ""
    nudges: int = 0  # times the agent was told to carry on in the same session

    def onto_calls(self) -> list[str]:
        return [f"{name}{'' if ok else '✗'}" for name, ok in self.tools]

    def absorb(self, part: "Run") -> None:
        """Fold one turn (or one resumed invocation) of the same session into this one."""
        self.ok = part.ok
        self.text = part.text or self.text
        self.session = part.session or self.session
        self.tokens_in += part.tokens_in
        self.tokens_cached += part.tokens_cached
        self.tokens_out += part.tokens_out
        self.tools.extend(part.tools)
        if part.error:
            self.error = f"{self.error} | {part.error}" if self.error else part.error

    def note(self, text: str) -> None:
        self.error = f"{self.error} | {text}" if self.error else text


@dataclass
class Launch:
    """Everything an adapter needs to start one session."""
    cwd: str
    prompt: str
    mcp_env: dict  # environment for the MCP server: FREEHANDS_DB, FREEHANDS_TOKEN, test hooks
    role: str
    purpose: str
    writable: bool  # may the harness change files in cwd
    raw_path: str | None = None
    on_spawn: Callable[[int], None] | None = None  # called with the harness pid (= its process group)
    timeout: float = DEFAULT_TIMEOUT_S  # for the whole session, every turn and wait included
    env: dict | None = None  # the harness process's own environment; None inherits the scheduler's
    goal: Callable[[], bool] | None = None  # has the session done what it is for? read from the store
    nudge: str = ""  # fixed text that tells the agent to carry on; empty = never nudge
    max_nudges: int = MAX_NUDGES
    idle: float = IDLE_S
    background_wait: float = BACKGROUND_WAIT_S

    def reached(self) -> bool:
        if self.goal is None:
            return False
        try:
            return bool(self.goal())
        except Exception:  # a busy store must not end a session
            return False


def server_spec() -> tuple[str, list[str]]:
    return sys.executable, [SERVER]


def bare(name: str) -> str:
    """mcp__onto__get_task (dsh) and mcp_onto_get_task (agy) -> get_task."""
    for prefix in ("mcp__onto__", "mcp_onto_", "onto__", "onto."):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


def kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def popen(cmd: list[str], launch: Launch, **kw) -> subprocess.Popen:
    """Start a harness as the leader of a new process group, and report its pid at once. If the
    report fails, the harness must not run unrecorded: it is killed before the error goes up."""
    proc = subprocess.Popen(cmd, cwd=launch.cwd, start_new_session=True, text=True, env=launch.env, **kw)
    if launch.on_spawn:
        try:
            launch.on_spawn(proc.pid)
        except BaseException:
            kill_group(proc.pid)
            proc.wait()
            raise
    return proc


def _drain(stream, sink: list[bytes]) -> None:
    """Take whatever is there as soon as it is there: a blocking full-buffer read would lose all of
    it if some leftover process kept the pipe open past the harness's exit."""
    fd = stream.fileno()
    try:
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                return
            sink.append(chunk)
    except OSError:  # closed under us
        return
    finally:
        try:
            stream.close()  # whoever held the pipe open is done with it now
        except OSError:
            pass


def _table() -> dict[int, tuple[int, str, str, str, int]]:
    """pid -> (ppid, state, start time, command, pgid) for every process."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat=,lstart=,command="], capture_output=True, text=True,
                         env={**os.environ, "LC_ALL": "C"}).stdout
    table = {}
    for line in out.splitlines():
        parts = line.split(None, 9)  # pid ppid pgid stat + lstart (5 words) + command
        if len(parts) < 9:
            continue
        try:
            table[int(parts[0])] = (int(parts[1]), parts[3], " ".join(parts[4:9]), parts[9] if len(parts) > 9 else "",
                                    int(parts[2]))
        except ValueError:
            continue
    return table


def _epoch(lstart: str) -> float:
    try:
        return time.mktime(time.strptime(lstart, "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return 0.0


class Family:
    """Every process a session started, followed through setsid and re-parenting (see the module doc)."""

    def __init__(self, root: int):
        self.root = root
        self.known: dict[int, str] = {}  # pid -> start time
        self.commands: dict[int, str] = {}
        self.poll()

    def poll(self) -> dict[int, tuple[int, str, str, str, int]]:
        table = _table()
        alive = {pid for pid, start in self.known.items() if pid in table and table[pid][2] == start}
        if self.root in table and self.root not in self.known:
            self.known[self.root] = table[self.root][2]
            alive.add(self.root)
        root_start = self.known.get(self.root)
        # The harness's own process group counts too: a job a short-lived shell put in the background
        # is re-parented before any poll can see its parent, but it keeps the group. Unless the group
        # id was reused by a later process (a different process now holds the root's pid), or the
        # member is older than the harness.
        group_ours = root_start is not None and (self.root not in table or table[self.root][2] == root_start)
        grew = True
        while grew:  # children of anything we know, and their children
            grew = False
            for pid, (ppid, _state, start, command, pgid) in table.items():
                if pid in self.known:
                    continue
                in_group = group_ours and pgid == self.root and _epoch(start) >= _epoch(root_start) - 1
                if ppid in alive or in_group:
                    self.known[pid], self.commands[pid] = start, command
                    alive.add(pid)
                    grew = True
        return table

    def alive(self, exclude: set[int] = frozenset()) -> list[int]:
        """Live, non-zombie members, without `exclude` and without the ontology MCP server (it lives
        and dies with its harness and is not work the agent waits for)."""
        table = self.poll()
        return [pid for pid, start in self.known.items()
                if pid in table and table[pid][2] == start and not table[pid][1].startswith("Z")
                and pid not in exclude and SERVER not in table[pid][3]]

    def kill(self) -> None:
        kill_group(self.root)
        table = _table()
        for pid, start in self.known.items():
            if pid in table and table[pid][2] == start:
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass


def wait_background(family: Family, launch: Launch, deadline: float, exclude: set[int] = frozenset()) -> bool:
    """Wait while the agent's background work runs. Returns False if the time ran out first."""
    while family.alive(exclude):
        if launch.reached():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(POLL_S)
    return True


def run_once(cmd: list[str], launch: Launch, deadline: float, families: list[Family]) -> tuple[int, list[dict], str, bool]:
    """Run one invocation of a one-shot harness until its process exits, or the session's time is up.
    Returns (code, events, stderr, timed_out). The invocation's Family is appended to `families` the
    moment it starts, so whoever catches an interrupt can kill it.

    The outcome is decided by the harness process exiting, not by its pipes closing: background
    work it started may hold them open. That work is left alone here; the caller decides.
    """
    proc = popen(cmd, launch, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    family = Family(proc.pid)
    families.append(family)
    out: list[bytes] = []
    err: list[bytes] = []
    readers = [threading.Thread(target=_drain, args=(proc.stdout, out), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, err), daemon=True)]
    for r in readers:
        r.start()
    timed_out = False
    try:
        while True:
            try:
                proc.wait(timeout=POLL_S)  # returns the moment the harness exits
                break
            except subprocess.TimeoutExpired:
                family.poll()  # keep the family tree up to date while it can still be traced
            if time.time() >= deadline:
                timed_out = True
                break
    finally:
        family.poll()
        if proc.poll() is None:  # timed out or interrupted: the harness goes now
            family.kill()
            proc.wait()
        for r in readers:
            r.join(timeout=2)
        for stream, reader in zip((proc.stdout, proc.stderr), readers):
            if not reader.is_alive():  # a pipe still held by background work stays with its reader
                try:
                    stream.close()
                except OSError:
                    pass
    stdout = b"".join(out).decode("utf-8", errors="replace")
    stderr = b"".join(err).decode("utf-8", errors="replace")
    if launch.raw_path:
        with open(launch.raw_path, "a", encoding="utf-8") as raw:
            raw.write(stdout)
            raw.write("\n--- stderr ---\n" + stderr[-8000:] + "\n--- end of invocation ---\n")
    events = []
    for line in stdout.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    return proc.returncode, events, stderr, timed_out


def headless(launch: Launch, harness: str, first: list[str],
             resume: Callable[[str, str], list[str]] | None,
             parse: Callable[[int, list[dict], str, bool], Run]) -> Run:
    """Drive a one-shot harness through a whole session: the first invocation, then, while the goal
    is not reached and a nudge is still possible, wait for its background work and resume the same
    harness session with the nudge. `resume(session_id, text)` builds the resume command."""
    started = time.time()
    deadline = started + launch.timeout
    total = Run(harness)
    families: list[Family] = []
    cmd = first
    try:
        while True:
            code, events, stderr, timed_out = run_once(cmd, launch, deadline, families)
            total.absorb(parse(code, events, stderr, timed_out))
            if timed_out:
                total.ok = False
                total.note(f"timed out after {launch.timeout:.0f}s")
                break
            if launch.reached():
                break
            can_nudge = bool(resume and launch.nudge and total.session) and total.nudges < launch.max_nudges
            if not can_nudge:
                break  # nothing could reach the goal now: no point waiting for background work
            if not wait_background(families[-1], launch, min(deadline, time.time() + launch.background_wait)):
                if time.time() >= deadline:
                    total.ok = False
                    total.note(f"timed out after {launch.timeout:.0f}s waiting for background work")
                    break
                total.note("background work still running after the wait; nudging anyway")
            if launch.reached():
                break
            total.nudges += 1
            total.note(f"nudged ({total.nudges}): the turn ended without reaching the goal")
            cmd = resume(total.session, launch.nudge)
    finally:
        for family in families:  # whatever the session started dies with it
            family.kill()
    total.seconds = time.time() - started
    return total
