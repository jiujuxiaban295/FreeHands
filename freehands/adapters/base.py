"""What every adapter shares: the normalized run report, starting a harness in its own process
group so the scheduler can record it and kill it whole, the rule for when a session is over, and
the probe that tells a session that is working from one that is stuck.

When a session is over. A reply is not the end: an agent often answers, waits for something it
started in the background, and answers again with the result. The end is the session's goal
being reached in the store (the scheduler passes `Launch.goal`: for an implementer, a submitted
change or a question to a person; for a reviewer, a verdict; and so on), or the session being
stuck (see below). So when a harness's turn ends without the goal:

    1. if processes the agent started are still running, wait for them (they are not killed);
    2. once they are done, tell the agent so in the same session (`Launch.nudge`, fixed text),
       and let it carry on, at most `max_nudges` times;
    3. once the goal is reached, nudge no more, but let the turn that reached it end by itself:
       an agent that submitted and is still running its tests or tidying up is not cut off. Only
       being stuck (or an optional hard timeout) stops a turn.
    4. when the session is over, kill everything it started.

Stuck, not slow. A session has no time limit of its own by default (`Launch.timeout` 0): some
work, a training run, a long build, takes hours, and the harnesses have their own limits for a
call that hangs. What FreeHands watches instead is whether anything happens (`Pulse`). Each of
these is a sign of life:

    * the harness writes output (an event, a message chunk, anything on stdout or stderr);
    * a process joins the session's family, or one of its members ends;
    * the family's processes use CPU: CPU_STEP seconds of it since the last sign of life. The
      harness process itself, the ontology MCP server and an ACP agent's helpers are left out:
      a runtime that idles still ticks, and would keep a session that waits on nothing alive.

A session with no sign of life for `Launch.stall` seconds is stuck: a turn is stopped, and a
wait for background work ends as if that work were a server left running (nudge anyway). Work
that prints nothing and uses almost no CPU for that long (waiting on a remote job) looks stuck
too; raise `stall` for it.

Alive, not progressing. A session can be very much alive and still go nowhere: an agent that
keeps talking, editing and undoing, re-running the same failing command. Unlike a long silent
step, that costs tokens all the time. So the probe also keeps a talk clock: it runs only while the
harness produces output (counted in buckets of up to TALK_BUCKET_S seconds), and it is reset by
progress. Progress is read every PROGRESS_CHECK_S seconds or so (`Launch.progress`, from the
scheduler: the store's fingerprint of the requirement, plus a fingerprint of the worktree's code
for a session that may write), and counts only when the value was never seen before in the
session, so an edit that is undone again is not progress. `Launch.churn` seconds of talk with no
progress = spinning: the turn is stopped, as for a stuck one. A long silent step (training, a
build) does not run the talk clock, so it is never taken for spinning.

"Everything it started" is tracked as a family tree, not a process group: harnesses run their
shells detached (dsh's bash sessions call setsid), so their work lives in other groups and
sessions. While the session runs, the process table is read every POLL_S seconds and every
descendant of the harness is recorded with its start time; an orphan is still recognised after
its parent dies and it is re-parented, and a recorded pid that now belongs to a later process
(different start time) is never touched.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(PACKAGE, "mcp_server.py")
DEFAULT_TIMEOUT_S = 0  # no hard limit on a session: being stuck ends it, not being long
DEFAULT_STALL_S = 900  # no sign of life for this long = stuck
DEFAULT_CHURN_S = 1800  # this much talk with no progress = spinning
PROGRESS_CHECK_S = 300  # how often progress is read, at most (it takes git commands)
TALK_BUCKET_S = 30  # output anywhere in a bucket of this many seconds counts the whole bucket as talk
CPU_STEP = 2.0  # CPU seconds the family must use since the last sign of life to count as one
IDLE_S = 5  # for an agent that stays alive (ACP): this long with no output and no background work = idle
MAX_NUDGES = 2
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
    limited: str | None = None  # the account's usage limit was hit: "timed" (comes back) or "balance" (a person must act)
    resets_at: float | None = None  # when a timed limit says it comes back, if it says
    limit_text: str = ""  # the harness's own words about the limit
    resumed: bool = False  # the session went on from an earlier one it loaded (`Launch.resume_session`)

    def onto_calls(self) -> list[str]:
        return [f"{name}{'' if ok else '✗'}" for name, ok in self.tools]

    def absorb(self, part: "Run") -> None:
        """Fold one turn (or one resumed invocation) of the same session into this one."""
        self.ok = part.ok
        self.text = part.text or self.text
        self.session = part.session or self.session
        self.resumed = self.resumed or part.resumed
        self.tokens_in += part.tokens_in
        self.tokens_cached += part.tokens_cached
        self.tokens_out += part.tokens_out
        self.tools.extend(part.tools)
        if part.error:
            self.error = f"{self.error} | {part.error}" if self.error else part.error
        if part.limited:
            self.limited, self.resets_at, self.limit_text = part.limited, part.resets_at, part.limit_text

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
    timeout: float = DEFAULT_TIMEOUT_S  # hard limit for the whole session, every turn and wait; 0 = none
    env: dict | None = None  # the harness process's own environment; None inherits the scheduler's
    goal: Callable[[], bool] | None = None  # has the session done what it is for? read from the store
    nudge: str = ""  # fixed text that tells the agent to carry on; empty = never nudge
    max_nudges: int = MAX_NUDGES
    idle: float = IDLE_S
    stall: float = DEFAULT_STALL_S  # no sign of life for this long = stuck; 0 = never judged stuck
    progress: Callable[[], str] | None = None  # a value that changes when the work moves; None = not watched
    churn: float = DEFAULT_CHURN_S  # this much talk with no progress = spinning; 0 = never judged spinning
    # v0.12, stage 3 (design 5.13): go on from an earlier, ended session of the same harness, by the id the
    # harness gave it then. Where the harness can load it, the agent remembers that session and is sent
    # `resume_prompt`; where it cannot (no such session, an error, a harness that has no way to), a new session
    # starts with `prompt`, as if nothing had been asked. `Run.resumed` says which happened.
    resume_session: str | None = None
    resume_prompt: str = ""
    tmp_dir: str | None = None  # a read-only session's own temp directory, the one place it may write (TMPDIR)
    model: str | None = None  # the model to run, in the harness's own naming; None = the harness's default
    effort: str | None = None  # reasoning effort, for a harness that takes it apart from the model (Codex)
    # Confinement for a harness with no sandbox of its own (design 7.3): nothing under `protect` may be
    # written, except the paths in `allow` (the session's temp directory, the store's files).
    protect: tuple[str, ...] = ()
    allow: tuple[str, ...] = ()
    # Set by the scheduler's main loop (Ctrl-C, SIGTERM, a person ending the requirement): the adapter
    # stops the session as it would a stuck one and kills everything it started. Signals reach only the
    # main thread, and a session runs in a thread of its own (design 7.6).
    cancel: threading.Event | None = None
    goal_errors: list[str] = field(default_factory=list)  # each kind of failed goal check, once

    def deadline(self, started: float) -> float:
        return started + self.timeout if self.timeout > 0 else math.inf

    def cancelled(self) -> bool:
        return bool(self.cancel and self.cancel.is_set())

    def reached(self) -> bool:
        if self.goal is None:
            return False
        try:
            return bool(self.goal())
        except Exception as failure:  # a busy store must not end a session, but the failure is reported
            text = f"goal check failed: {type(failure).__name__}: {failure}"[:300]
            if text not in self.goal_errors:
                self.goal_errors.append(text)
            return False


# --- the account's usage limit (design 8.6) --------------------------------------------------------
#
# Seen for real: Codex (codex-cli 0.172.0), a `turn.failed` event: "You've hit your usage limit.
# Upgrade to Pro (...), visit ... to purchase more credits or try again at 9:56 PM." agy (1.5.18) on a
# Claude model, as an ordinary reply that ends the turn normally, with no tool call: "⚠ Third-party
# quota reached. Please switch to Gemini models or upgrade your subscription to increase your limits.
# Resets in 4h46m0s." (see `limit_in_reply`). No dsh limit has been seen yet.
BALANCE = re.compile(r"insufficient[ _]balance|insufficient[ _]funds|\bbilling\b|\bpayment\b", re.I)
TIMED = re.compile(r"usage[ _]limit|rate[ _]limit|\bquota\b|\b429\b(?=[^\d]{0,40}(?:too many|request|rate|limit))"
                   r"|(?:status|code|http|error)[^\w]{0,3}429\b", re.I)
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"), 1)}
_AT = re.compile(r"try again (?:at|after)\s+(?:(?P<mon>[A-Za-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?"
                 r"(?:\s+(?P<year>\d{4}))?,?\s+(?:at\s+)?)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ampm>[AaPp]\.?[Mm]\.?)?",
                 re.I)
_IN = re.compile(r"(?:try again|resets?) in\s+(?:(?P<h>\d+)\s*h(?:ours?|rs?)?)?\s*(?:(?P<m>\d+)\s*m(?:in(?:ute)?s?)?)?"
                 r"\s*(?:(?P<s>\d+)\s*s(?:ec(?:ond)?s?)?)?", re.I)


def resets_at(text: str, now: float | None = None) -> float | None:
    """When a limit message says it comes back, read as local time; a time of day already past
    today means tomorrow. None if it does not say."""
    now = time.time() if now is None else now
    m = _AT.search(text)
    if m:
        hour, minute = int(m["h"]), int(m["m"] or 0)
        if m["ampm"]:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if m["ampm"][0] in "Pp" else 0)
        if hour > 23 or minute > 59:
            return None
        today = datetime.datetime.fromtimestamp(now)
        if m["mon"]:
            month = MONTHS.get(m["mon"].lower()[:3])
            if not month:
                return None
            try:
                when = datetime.datetime(int(m["year"] or today.year), month, int(m["day"]), hour, minute)
            except ValueError:
                return None
            if not m["year"] and when.timestamp() < now - 86400:
                when = when.replace(year=when.year + 1)  # "Jan 2" read in late December
            return when.timestamp()
        when = today.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if when.timestamp() <= now:
            when += datetime.timedelta(days=1)
        return when.timestamp()
    m = _IN.search(text)
    if m and any(m.group(k) for k in ("h", "m", "s")):
        return now + int(m["h"] or 0) * 3600 + int(m["m"] or 0) * 60 + int(m["s"] or 0)
    return None


def usage_limit(text: str, now: float | None = None) -> tuple[str | None, float | None]:
    """("timed", when or None), ("balance", None), or (None, None) for any other failure. A message
    that says when it comes back is timed whatever else it says."""
    if not text:
        return None, None
    when = resets_at(text, now)
    if TIMED.search(text) and (when or not BALANCE.search(text)):
        return "timed", when
    if BALANCE.search(text):
        return "balance", None
    return None, None


REPLY_MAX = 800  # a limit notice is short; a real answer that happens to mention quotas is not one
NOTICE = re.compile(r"(?:quota|usage[ _]limit|rate[ _]limit|limit)\W{0,3}(?:has been |was |is )?(?:reached|exceeded|hit)"
                    r"|hit (?:your|the) [\w -]{0,30}limit|out of (?:quota|credits)", re.I)


def limit_in_reply(text: str, calls: int) -> tuple[str | None, float | None]:
    """A harness that reports the limit as its reply (agy): a short turn with no tool call at all whose
    text reads as a usage limit. A turn that did anything, or said much, is an answer, not the notice."""
    text = (text or "").strip()
    if calls or not text or len(text) > REPLY_MAX or not NOTICE.search(text):
        return None, None
    return usage_limit(text)


def mark_limit(run: Run, text: str | None = None) -> Run:
    """Look at a failed run's error (or `text`) for an account limit and record it on the run."""
    if run.limited or run.ok:
        return run
    words = run.error if text is None else text
    kind, when = usage_limit(words)
    if kind:
        run.limited, run.resets_at, run.limit_text = kind, when, words[:500]
    return run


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


SEATBELT = "/usr/bin/sandbox-exec"


def can_confine() -> bool:
    """macOS's own sandbox, the one Codex uses for its commands. Elsewhere a session is not confined."""
    return os.path.exists(SEATBELT)


def _sb(path: str) -> str:
    return json.dumps(os.path.realpath(path))  # the sandbox sees real paths (/private/var, not /var)


def confinement(launch: Launch) -> list[str]:
    """The command prefix that runs a harness, and everything it starts, under `launch.protect`."""
    if not launch.protect or not can_confine():
        return []
    deny = " ".join(f"(subpath {_sb(p)})" for p in launch.protect)
    allow = " ".join(f"(subpath {_sb(p)})" if os.path.isdir(p) else f"(literal {_sb(p)})" for p in launch.allow)
    profile = f"(version 1)(allow default)(deny file-write* {deny})" + (f"(allow file-write* {allow})" if allow else "")
    return [SEATBELT, "-p", profile]


def confined(launch: Launch) -> bool:
    return bool(confinement(launch))


def popen(cmd: list[str], launch: Launch, **kw) -> subprocess.Popen:
    """Start a harness as the leader of a new process group, and report its pid at once. If the
    report fails, the harness must not run unrecorded: it is killed before the error goes up.
    sandbox-exec replaces itself with the harness, so the pid is the harness's either way."""
    cmd = [*confinement(launch), *cmd]
    proc = subprocess.Popen(cmd, cwd=launch.cwd, start_new_session=True, text=True, env=launch.env, **kw)
    if launch.on_spawn:
        try:
            launch.on_spawn(proc.pid)
        except BaseException:
            kill_group(proc.pid)
            proc.wait()
            raise
    return proc


def _drain(stream, sink: list[bytes], heard: Callable[[], None] | None = None) -> None:
    """Take whatever is there as soon as it is there: a blocking full-buffer read would lose all of
    it if some leftover process kept the pipe open past the harness's exit."""
    fd = stream.fileno()
    try:
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                return
            sink.append(chunk)
            if heard:
                heard()
    except OSError:  # closed under us
        return
    finally:
        try:
            stream.close()  # whoever held the pipe open is done with it now
        except OSError:
            pass


_SCAN = {"at": 0.0, "table": None, "count": 0}
_SCAN_LOCK = threading.Lock()
SCAN_TTL = POLL_S * 0.9  # one scan of the process table serves every session polling within this long


def _table(fresh: bool = True) -> dict[int, tuple[int, str, str, str, int, float]]:
    """pid -> (ppid, state, start time, command, pgid, CPU seconds) for every process. The polls a running
    harness gets every POLL_S (`fresh=False`) share one scan among all sessions running at once (design
    7.6): reading the table costs ~33 ms at ~900 processes. Anything that must see a process that has
    only just started or ended (a family's first look at its harness, a wait for background work, a
    kill) reads it fresh."""
    with _SCAN_LOCK:
        if not fresh and _SCAN["table"] is not None and time.monotonic() - _SCAN["at"] < SCAN_TTL:
            return _SCAN["table"]
        table = _scan()
        _SCAN.update(at=time.monotonic(), table=table, count=_SCAN["count"] + 1)
        return table


def _scan() -> dict[int, tuple[int, str, str, str, int, float]]:
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat=,time=,lstart=,command="], capture_output=True,
                         text=True, env={**os.environ, "LC_ALL": "C"}).stdout
    table = {}
    for line in out.splitlines():
        parts = line.split(None, 10)  # pid ppid pgid stat time + lstart (5 words) + command
        if len(parts) < 10:
            continue
        try:
            table[int(parts[0])] = (int(parts[1]), parts[3], " ".join(parts[5:10]),
                                    parts[10] if len(parts) > 10 else "", int(parts[2]), cpu_seconds(parts[4]))
        except ValueError:
            continue
    return table


def cpu_seconds(text: str) -> float:
    """ps's cumulative CPU time: macOS writes MMM:SS.ss, Linux [DD-]HH:MM:SS."""
    days, _, rest = text.rpartition("-")
    total = 0.0
    for part in rest.split(":"):
        total = total * 60 + float(part)
    return total + (int(days) * 86400 if days else 0)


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
        self.cpu: dict[int, float] = {}  # pid -> CPU seconds, the most seen (kept after it ends)
        self.ended: set[int] = set()  # members seen to have ended
        self.poll()

    def poll(self, fresh: bool = True) -> dict[int, tuple[int, str, str, str, int, float]]:
        table = _table(fresh)
        alive = {pid for pid, start in self.known.items() if pid in table and table[pid][2] == start}
        self.ended.update(pid for pid in self.known if pid not in alive)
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
            for pid, (ppid, _state, start, command, pgid, _cpu) in table.items():
                if pid in self.known:
                    continue
                in_group = group_ours and pgid == self.root and _epoch(start) >= _epoch(root_start) - 1
                if ppid in alive or in_group:
                    self.known[pid], self.commands[pid] = start, command
                    alive.add(pid)
                    grew = True
        for pid in alive:
            self.cpu[pid] = max(self.cpu.get(pid, 0.0), table[pid][5])
        return table

    def changes(self) -> int:
        """Grows each time a process joins the family or one of its members ends."""
        return len(self.known) + len(self.ended)

    def work(self, exclude: set[int] = frozenset()) -> float:
        """CPU seconds the family's members have used, without the harness itself, the ontology MCP
        server and `exclude` (see the module doc: what idles still ticks)."""
        return sum(cpu for pid, cpu in self.cpu.items()
                   if pid != self.root and pid not in exclude and SERVER not in self.commands.get(pid, ""))

    def alive(self, exclude: set[int] = frozenset()) -> list[int]:
        """Live, non-zombie members, without `exclude` and without the ontology MCP server (it lives
        and dies with its harness and is not work the agent waits for)."""
        table = self.poll()
        return [pid for pid, start in self.known.items()
                if pid in table and table[pid][2] == start and not table[pid][1].startswith("Z")
                and pid not in exclude and SERVER not in table[pid][3]]

    def kill(self) -> None:
        kill_group(self.root)
        table = _table(fresh=True)
        for pid, start in self.known.items():
            if pid in table and table[pid][2] == start:
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass


class Pulse:
    """Signs of life, and of progress, of one session (see the module doc). Output reaches it from
    the reader threads (`heard`); `check()`, called after the families were polled, looks at the
    processes and, now and then, at progress."""

    def __init__(self, stall: float, exclude: set[int] | None = None,
                 progress: Callable[[], str] | None = None, churn: float = 0.0,
                 cancel: threading.Event | None = None):
        self.stall, self.cancel = stall, cancel
        self.exclude = exclude if exclude is not None else set()  # shared with the caller: it may grow
        self.families: list[Family] = []
        self.last = time.time()  # the last sign of life
        self._at = self.last  # when the baseline below was taken
        self._seen = (0, 0.0)  # (family changes, CPU seconds) at the baseline
        self.progress, self.churn = progress, churn
        self.bucket = min(TALK_BUCKET_S, churn / 20) if churn > 0 else TALK_BUCKET_S
        self.every = min(PROGRESS_CHECK_S, churn / 6) if churn > 0 else PROGRESS_CHECK_S
        self._talk: set[int] = set()  # buckets with output since the last progress
        self._markers: set[str] = set()  # every progress value seen in the session
        self._read = 0.0  # when progress was last read
        self.reason: str | None = None  # what the last check() found: "stuck", "spinning" or None

    @classmethod
    def of(cls, launch: "Launch", exclude: set[int] | None = None) -> "Pulse":
        return cls(launch.stall, exclude, launch.progress, launch.churn, launch.cancel)

    def watch(self, family: Family) -> None:
        self.families.append(family)

    def beat(self) -> None:
        """A sign of life that is not talk: a process started, a request sent."""
        self.last = time.time()

    def heard(self) -> None:
        """The harness said something: a sign of life, and talk."""
        now = time.time()
        self.last = now
        self._talk.add(int(now // self.bucket))

    def talked(self) -> float:
        return len(self._talk) * self.bucket

    def _progressed(self) -> bool:
        self._read = time.time()
        try:
            marker = self.progress()
        except Exception:  # a busy store or a git hiccup: no evidence against the session, so none is held
            return True
        new = marker not in self._markers
        self._markers.add(marker)
        return new

    def spinning(self) -> bool:
        if self.progress is None or self.churn <= 0:
            return False
        over = self.talked() >= self.churn
        if (over or time.time() - self._read >= self.every) and self._progressed():
            self._talk.clear()
            return False
        return over

    def check(self) -> str | None:
        if self.cancel is not None and self.cancel.is_set():
            self.reason = "cancelled"
        else:
            self.reason = "stuck" if self.stalled() else "spinning" if self.spinning() else None
        return self.reason

    def why(self, reason: str | None = None) -> str:
        if (reason or self.reason) == "cancelled":
            return "interrupted"
        if (reason or self.reason) == "spinning":
            return (f"spinning: {self.talked():g}s of output with no new change to the code or the store "
                    f"(churn {self.churn:g}s)")
        return self._why_stuck()

    def stalled(self) -> bool:
        now = time.time()
        changes = sum(f.changes() for f in self.families)
        cpu = sum(f.work(self.exclude) for f in self.families)
        if changes != self._seen[0] or cpu - self._seen[1] >= CPU_STEP:
            self.last = now
        if self.last > self._at:  # CPU counts from the last sign of life, so idle ticks never add up to one
            self._at, self._seen = now, (changes, cpu)
        return self.stall > 0 and now - self.last >= self.stall

    def _why_stuck(self) -> str:
        return (f"stuck: no output, no process started or ended, and under {CPU_STEP:.0f}s of CPU "
                f"for {self.stall:g}s")


def wait_background(family: Family, launch: Launch, deadline: float, exclude: set[int] = frozenset(),
                    pulse: Pulse | None = None) -> bool:
    """Wait while the agent's background work runs. Returns False if the time ran out first, or the
    work showed no sign of life for `launch.stall` (the caller tells which by the clock)."""
    if pulse is None:
        pulse = Pulse(launch.stall)
        pulse.watch(family)
    while family.alive(exclude):
        if launch.reached():
            return True
        if time.time() >= deadline or launch.cancelled() or pulse.stalled():
            return False
        time.sleep(POLL_S)
    return True


def run_once(cmd: list[str], launch: Launch, deadline: float, families: list[Family],
             pulse: Pulse | None = None) -> tuple[int, list[dict], str, bool]:
    """Run one invocation of a one-shot harness until its process exits, or it is cut off: the
    session's time is up, or it is stuck or spinning (`pulse.reason`). Returns (code, events, stderr, cut_off); the caller tells
    which by the clock. The invocation's Family is appended to `families` the moment it starts, so
    whoever catches an interrupt can kill it.

    The outcome is decided by the harness process exiting, not by its pipes closing: background
    work it started may hold them open. That work is left alone here; the caller decides.
    """
    proc = popen(cmd, launch, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    family = Family(proc.pid)
    families.append(family)
    if pulse is None:
        pulse = Pulse.of(launch)
    pulse.watch(family)
    pulse.beat()  # starting an invocation is a sign of life
    out: list[bytes] = []
    err: list[bytes] = []
    readers = [threading.Thread(target=_drain, args=(proc.stdout, out, pulse.heard), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, err, pulse.heard), daemon=True)]
    for r in readers:
        r.start()
    timed_out = False
    try:
        while True:
            try:
                proc.wait(timeout=POLL_S)  # returns the moment the harness exits
                break
            except subprocess.TimeoutExpired:
                family.poll(fresh=False)  # keep the family tree up to date (one scan shared by all sessions)
            if time.time() >= deadline or pulse.check():
                timed_out = True
                break
    finally:
        family.poll()
        if proc.poll() is None:  # cut off or interrupted: the harness goes now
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
    deadline = launch.deadline(started)
    total = Run(harness)
    families: list[Family] = []
    pulse = Pulse.of(launch)
    cmd = first
    try:
        while True:
            if launch.cancelled():
                total.ok = False
                total.note("interrupted")
                break
            code, events, stderr, cut_off = run_once(cmd, launch, deadline, families, pulse)
            total.absorb(mark_limit(parse(code, events, stderr, cut_off)))
            if total.limited:  # every call would fail the same way: no nudge, no waiting (design 8.6)
                total.ok = False
                total.note(f"the account's usage limit was hit ({total.limited}); not nudged")
                break
            if cut_off:
                total.ok = False
                total.note(f"timed out after {launch.timeout:.0f}s" if time.time() >= deadline else pulse.why())
                break
            if launch.reached():
                break
            can_nudge = bool(resume and launch.nudge and total.session) and total.nudges < launch.max_nudges
            if not can_nudge:
                break  # nothing could reach the goal now: no point waiting for background work
            waiting = Pulse(launch.stall, cancel=launch.cancel)  # for the background work alone: the harness has exited
            waiting.watch(families[-1])
            if not wait_background(families[-1], launch, deadline, pulse=waiting):
                if time.time() >= deadline:
                    total.ok = False
                    total.note(f"timed out after {launch.timeout:.0f}s waiting for background work")
                    break
                total.note(f"background work still running but {waiting.why()}; nudging anyway")
            if launch.reached():
                break
            if launch.cancelled():
                total.ok = False
                total.note("interrupted")
                break
            total.nudges += 1
            total.note(f"nudged ({total.nudges}): the turn ended without reaching the goal")
            cmd = resume(total.session, launch.nudge)
    finally:
        for family in families:  # whatever the session started dies with it
            family.kill()
    total.seconds = time.time() - started
    return total
