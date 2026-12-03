"""A harness without a model, for testing the state machine and the scheduler for free.

It behaves like a real harness from the outside: it is started as its own process in the
worktree, starts the MCP server itself, and talks to it over stdio. What it does in between
is a scenario: a Python function `scenario(agent) -> str` named "package.module:function".
The function reads state through the tools, edits files in `agent.cwd`, and returns the
session's final text. Because every session is a fresh process, a scenario decides from the
stored state, exactly as a model would have to.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import time

if not __package__:  # started by path
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from freehands.adapters.base import Launch, Run, headless, server_spec  # noqa: E402

SELF = os.path.abspath(__file__)


def run(launch: Launch, scenario: str) -> Run:
    """Like a real one-shot harness: each invocation is a process; a resumed one carries the same
    session id and gets the nudge as its prompt (scenarios read it as `agent.nudge`)."""
    def env(session: str, nudge: str = "") -> dict:
        return {**(launch.env if launch.env is not None else os.environ),
                "FREEHANDS_FAKE_SCENARIO": scenario,
                "FREEHANDS_FAKE_ROLE": launch.role,
                "FREEHANDS_FAKE_PURPOSE": launch.purpose,
                "FREEHANDS_FAKE_SESSION": session,
                "FREEHANDS_FAKE_NUDGE": nudge,
                "FREEHANDS_FAKE_RESUMED": "1" if loaded else "",
                "FREEHANDS_FAKE_MEMORY": memory_path(launch, session),
                "FREEHANDS_FAKE_MCP_ENV": json.dumps(launch.mcp_env),
                "FREEHANDS_FAKE_PATH": os.pathsep.join(sys.path)}

    # A session that ended can be loaded again by its id, as a real harness loads one from its own directory
    # (design 5.13): what the scenario kept in `agent.memory` is the stand-in for what a model remembers. It
    # lives in a file beside the store; with the file gone, the session cannot be loaded, and a new one starts.
    asked = launch.resume_session
    loaded = bool(asked) and os.path.exists(memory_path(launch, asked))
    session = asked if loaded else f"fake-{os.getpid()}-{time.time_ns()}"
    first = Launch(**{**launch.__dict__, "env": env(session)})
    holder = {"launch": first}

    def resume(session_id: str, text: str) -> list[str]:
        holder["launch"].env = env(session_id, text)  # the next invocation's environment
        return [sys.executable, SELF]

    def parse(code: int, events: list[dict], stderr: str, timed_out: bool) -> Run:
        part = Run("fake", code == 0 and not timed_out, session=session)
        for event in events:
            if event.get("type") == "tool":
                part.tools.append((event["name"], event["ok"]))
            elif event.get("type") == "final":
                part.text = event.get("text", "")
        if timed_out:
            part.error = "cut off by FreeHands"
        elif code != 0:
            part.error = stderr[-1500:]
        return part

    run = headless(first, "fake", [sys.executable, SELF], resume, parse)
    run.resumed = loaded
    if asked and not loaded:
        run.note("could not load the earlier session (no such session); started a new one")
    return run


def memory_path(launch: Launch, session: str) -> str:
    home = os.path.dirname(launch.mcp_env.get("FREEHANDS_DB") or "") or launch.cwd
    return os.path.join(home, "fake-sessions", "".join(c for c in session if c.isalnum() or c in "-_") + ".json")


class Agent:
    """What a scenario sees: the tool list, a way to call tools, the worktree, and its role."""

    def __init__(self, server: subprocess.Popen, role: str, purpose: str):
        self.server, self.role, self.purpose = server, role, purpose
        self.cwd = os.getcwd()
        self.session = os.environ.get("FREEHANDS_FAKE_SESSION", "")
        self.nudge = os.environ.get("FREEHANDS_FAKE_NUDGE", "")  # set when the session is being resumed
        # An earlier session was loaded: `memory` holds what the scenario kept in it then; else it is empty.
        self.resumed = bool(os.environ.get("FREEHANDS_FAKE_RESUMED"))
        self.memory: dict = {}
        self._memory_path = os.environ.get("FREEHANDS_FAKE_MEMORY", "")
        if self._memory_path and os.path.exists(self._memory_path):
            with open(self._memory_path, encoding="utf-8") as f:
                self.memory = json.load(f)
        self._id = 0
        self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "fake", "version": "0"}})
        self.tools = [t["name"] for t in self.request("tools/list", {})["tools"]]

    def request(self, method: str, params: dict) -> dict:
        self._id += 1
        self.server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method,
                                            "params": params}) + "\n")
        self.server.stdin.flush()
        line = self.server.stdout.readline()
        if not line:
            raise RuntimeError("the MCP server went away")
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["result"]

    def call(self, name: str, /, **args):
        """Returns the parsed result, or raises Refused with the server's text."""
        result = self.request("tools/call", {"name": name, "arguments": args})
        body = result["content"][0]["text"]
        print(json.dumps({"type": "tool", "name": name, "ok": not result["isError"]}), flush=True)
        if result["isError"]:
            raise Refused(body)
        return json.loads(body)

    def try_call(self, name: str, /, **args):
        """Like call, but returns the refusal text instead of raising."""
        try:
            return self.call(name, **args)
        except Refused as refusal:
            return str(refusal)

    def write(self, path: str, body: str) -> None:
        full = os.path.join(self.cwd, path)
        os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(body)

    def read(self, path: str) -> str:
        with open(os.path.join(self.cwd, path), encoding="utf-8") as f:
            return f.read()

    def remember(self) -> None:
        """Keep `memory` for a later session that loads this one."""
        if self._memory_path:
            os.makedirs(os.path.dirname(self._memory_path), exist_ok=True)
            with open(self._memory_path, "w", encoding="utf-8") as f:
                json.dump(self.memory, f, ensure_ascii=False)


def settle_at_once(agent: Agent) -> str:
    """What a scenario does in the conversation before the plan when it has nothing to say there (it was written
    without one, or the test is about something later): it reads the requirement and says the direction is
    settled, reading the person's words back. A scenario that takes part in the conversation sets
    `converses = True` on its function and is called for `converse` sessions like for any other."""
    req = agent.call("get_requirement")
    said = [t["text"] for t in req["conversation"]["turns"] if t["who"] == "person" and t["text"]]
    agent.call("reply", kind="settled", reading="\n".join([req["requirement"]["text"], *said]))
    return "settled"


def scan_at_once(agent: Agent) -> str:
    """What a scenario does in the scan before the plan (design 5.14) when it was written without one, or the test
    is about something later: it reads what the system hands the reviewer and hands in a report that says only
    that. A scenario that scans for itself sets `scans = True` on its function and is called for `scan` sessions
    like for any other."""
    brief = agent.call("get_requirement")
    said = [t["text"] for t in brief["conversation"] if t["who"] == "person" and t["text"]]
    agent.call("report_scan", asked="\n".join(f"P{i + 1}: {text}" for i, text in
                                               enumerate([brief["requirement"]["text"], *said])),
               code="(scripted scan: the repository was not read)")
    return "scanned"


class Refused(Exception):
    pass


def main() -> None:
    for entry in os.environ.get("FREEHANDS_FAKE_PATH", "").split(os.pathsep):
        if entry and entry not in sys.path:
            sys.path.append(entry)
    module, _, func = os.environ["FREEHANDS_FAKE_SCENARIO"].partition(":")
    scenario = getattr(importlib.import_module(module), func)
    command, args = server_spec()
    server = subprocess.Popen([command, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                              env={**os.environ, **json.loads(os.environ["FREEHANDS_FAKE_MCP_ENV"])})
    try:
        agent = Agent(server, os.environ["FREEHANDS_FAKE_ROLE"], os.environ["FREEHANDS_FAKE_PURPOSE"])
        if agent.purpose == "converse" and not getattr(scenario, "converses", False):
            text = settle_at_once(agent)
        elif agent.purpose == "scan" and not getattr(scenario, "scans", False):
            text = scan_at_once(agent)
        else:
            text = scenario(agent) or ""
        agent.remember()
        print(json.dumps({"type": "final", "text": text}, ensure_ascii=False), flush=True)
    finally:
        server.stdin.close()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
