"""Any agent that speaks ACP (agy acp, verified on agy 1.5.18; dsh acp also works). The MCP server
is passed in `session/new`, which is why agy is driven this way: its own MCP configuration is
global only.

Permission requests come back here and are answered by policy, never by a person: ontology
tools and the allowed kinds are approved once, everything else is rejected. A session that may
write gets edits and commands; a read-only session confined by the OS sandbox (a reviewer, which
must run the tests) gets commands but never edits; any other read-only session only reads.

`Launch.resume_session` (design 5.13) loads an ended session again with `session/load` instead of starting
a new one (verified on agy 1.5.19, across processes); a load that fails falls back to `session/new`.

`Launch.model` is set with `session/set_model` right after `session/new` (agy 1.5.18 names models
like `claude-sonnet-5-5-medium`, the thinking level included). A model the agent does not offer
fails the session: it never runs silently on another model.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time

from ..tools import TOOLS
from .base import POLL_S, Family, Launch, Pulse, Run, confined, limit_in_reply, mark_limit, popen, server_spec

READ_KINDS = ("read", "search", "think", "fetch")
CONFINED_KINDS = READ_KINDS + ("execute",)  # the sandbox, not the policy, keeps the files as they are
WRITE_KINDS = READ_KINDS + ("edit", "execute", "move", "delete")
NUDGE = ("The system did not allow this action, by policy: {what}. This is not an error and will not change. "
         "Finish your task without it, using only what you were allowed to do.")


def onto_tool(title: str) -> str | None:
    """The ontology tool a call title names, or None. The title must be exactly a prefixed tool name,
    optionally followed by its arguments as one JSON object: anything else (a shell command that
    merely starts with or mentions a tool name) must not be approved as an ontology call."""
    m = re.match(r"\s*(?:Run\s+)?(?:mcp_onto_|mcp__onto__|onto__|onto\.)([A-Za-z_]+)", title or "")
    if not m or m.group(1) not in TOOLS:
        return None
    rest = title[m.end():].strip()
    if rest.startswith(":"):
        rest = rest[1:].strip()
    if rest:
        try:
            if not isinstance(json.loads(rest), dict):
                return None
        except ValueError:
            return None
    return m.group(1)


def run(launch: Launch, agent_cmd: list[str] | None = None, harness: str = "agy") -> Run:
    agent_cmd = agent_cmd or ["agy", "acp"]
    allow_kinds = WRITE_KINDS if launch.writable else CONFINED_KINDS if confined(launch) else READ_KINDS
    raw_file = open(launch.raw_path, "w", encoding="utf-8") if launch.raw_path else None  # before the agent exists
    try:
        proc = popen(agent_cmd, launch, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                     bufsize=1)
    except BaseException:
        if raw_file:
            raw_file.close()
        raise
    family = Family(proc.pid)
    helpers: set[int] = {proc.pid}
    pulse = Pulse.of(launch, exclude=helpers)  # the agent's helpers idle and still tick: not its work
    pulse.watch(family)
    inbox: queue.Queue = queue.Queue()

    def pump():
        for line in proc.stdout:
            pulse.heard()  # anything the agent says is a sign of life, and talk
            if raw_file:
                raw_file.write(line)
            try:
                inbox.put(json.loads(line))
            except ValueError:
                pass
        inbox.put(None)

    pumper = threading.Thread(target=pump, daemon=True)
    pumper.start()
    run = Run(harness)
    started = time.time()
    deadline = launch.deadline(started)
    chunks: list[str] = []
    titles: dict[str, str] = {}
    kinds: dict[str, str] = {}
    rejected: list[str] = []
    gone = [False]  # the agent process has exited
    cut = [False]  # stopped mid-turn (stuck or out of time): it gets no grace to exit by itself
    counter = [0]

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def answer(msg):
        params = msg.get("params") or {}
        if msg["method"] != "session/request_permission":
            send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
            return
        call = params.get("toolCall") or {}
        title = call.get("title") or titles.get(call.get("toolCallId"), "")
        kind = call.get("kind") or kinds.get(call.get("toolCallId"))
        # By title only when the kind does not say otherwise: a shell, edit or delete call is never an
        # ontology call, whatever its title claims.
        by_title = onto_tool(title) is not None and kind not in ("execute", "edit", "delete", "move")
        allowed = by_title or kind in allow_kinds
        wanted = "allow_once" if allowed else "reject_once"
        if not allowed:
            rejected.append(title or call.get("kind") or "?")
        option = next((o for o in params.get("options") or [] if o.get("kind") == wanted), None)
        outcome = {"outcome": "selected", "optionId": option["optionId"]} if option else {"outcome": "cancelled"}
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})

    def update(params):
        u = params.get("update") or {}
        kind = u.get("sessionUpdate")
        if kind in ("tool_call", "tool_call_update") and u.get("kind"):
            kinds[u.get("toolCallId")] = u["kind"]  # a later permission request may leave it out
        if kind == "agent_message_chunk":
            chunks.append((u.get("content") or {}).get("text", ""))
        elif kind == "tool_call":
            titles[u.get("toolCallId")] = u.get("title") or ""
        elif kind == "tool_call_update" and u.get("status") in ("completed", "failed"):
            name = onto_tool(u.get("title") or titles.get(u.get("toolCallId"), ""))
            if name:
                run.tools.append((name, u.get("status") == "completed"))

    def handle(msg) -> None:
        """A request or a notification from the agent (not a reply to us)."""
        if "method" in msg and "id" in msg:
            answer(msg)
        elif msg.get("method") == "session/update":
            update(msg.get("params") or {})

    def call(method, params):
        counter[0] += 1
        rid = counter[0]
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        pulse.beat()  # a new request starts new work
        # A turn runs until the agent ends it, even after the goal is reached: an agent that submitted
        # and is still checking its work is not cut off. Only being stuck or spinning (or a hard timeout) stops it.
        while True:
            now = time.time()
            if now >= deadline:
                cut[0] = True
                raise TimeoutError(f"timed out after {launch.timeout:.0f}s during {method}")
            try:
                msg = inbox.get(timeout=min(POLL_S, max(0.01, deadline - now)))
                empty = False
            except queue.Empty:
                empty = True
                family.poll(fresh=False)  # trace what the agent starts (one scan shared by all sessions)
            if pulse.check():  # also while messages flow: an agent that never stops talking may be spinning
                cut[0] = True
                raise TimeoutError(f"{pulse.why()} during {method}")
            if empty:
                continue
            if msg is None:
                gone[0] = True
                raise RuntimeError(f"agent exited during {method}")
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {json.dumps(msg['error'], ensure_ascii=False)[:300]}")
                return msg.get("result") or {}
            handle(msg)

    def settle() -> str:
        """After a turn: wait while the agent's background work runs or the agent goes on talking by
        itself, until it has been quiet for `launch.idle`. If the goal gets reached meanwhile, it still
        waits for quiet, so the agent's wrap-up is not cut off. Returns "idle", "gone" (the agent
        exited), "waited" (background work still runs but shows no sign of life: a server left
        running, say), "spinning" or "timeout"."""
        last = time.time()
        while True:
            now = time.time()
            if now >= deadline:
                return "timeout"
            if launch.cancelled():
                return "cancelled"
            if pulse.spinning():  # an agent that goes on talking by itself, with nothing to show for it
                return "spinning"
            busy = bool(family.alive(helpers)) and not launch.reached()
            if busy:
                if pulse.stalled():
                    return "waited"
                last = now  # something the agent started is still running
            elif now - last >= launch.idle:
                return "idle"
            try:
                msg = inbox.get(timeout=POLL_S)
            except queue.Empty:
                continue
            if msg is None:
                gone[0] = True
                return "gone"
            last = time.time()
            handle(msg)

    def add_usage(result):
        usage = result.get("usage") or {}
        cached = usage.get("cachedReadTokens", 0)
        run.tokens_in += usage.get("inputTokens", 0) + cached
        run.tokens_cached += cached
        run.tokens_out += usage.get("outputTokens", 0)

    command, args = server_spec()
    try:
        hello = call("initialize", {"protocolVersion": 1, "clientInfo": {"name": "freehands", "version": "0.1.0"},
                                    "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                                           "terminal": False}})
        where = {"cwd": os.path.abspath(launch.cwd), "mcpServers": [
            {"name": "onto", "command": command, "args": args,
             "env": [{"name": k, "value": v} for k, v in launch.mcp_env.items()]}]}
        session = None
        if launch.resume_session:
            # Go on from an earlier session (design 5.13). The MCP server is given again: it carries this
            # session's token, and the earlier one's was revoked. Whatever goes wrong, short of the agent
            # dying or the time running out, a new session starts instead: the store holds all that was said.
            if (hello.get("agentCapabilities") or {}).get("loadSession") is False:
                run.note("the agent cannot load an earlier session; started a new one")
            else:
                try:
                    session = call("session/load", {"sessionId": launch.resume_session, **where})
                    session["sessionId"] = launch.resume_session
                    run.resumed = True
                except RuntimeError as failure:
                    if gone[0]:
                        raise
                    run.note(f"could not load the earlier session ({str(failure)[:160]}); started a new one")
                # The agent replays the loaded session's turns as updates: they are not this session's work.
                chunks.clear(), titles.clear(), kinds.clear(), rejected.clear(), run.tools.clear()
        if session is None:
            session = call("session/new", where)
        run.session = session.get("sessionId")
        if launch.model:
            offered = [m.get("modelId") for m in (session.get("models") or {}).get("availableModels") or []]
            if offered and launch.model not in offered:
                raise RuntimeError(f"model {launch.model} is not offered; this agent offers: {', '.join(offered)}")
            call("session/set_model", {"sessionId": run.session, "modelId": launch.model})
            run.note(f"model {launch.model}")
        # Processes the agent runs for itself (helpers, its MCP clients) before any work begins are not
        # background work it waits for.
        helpers.update(family.alive())

        def prompt(text: str) -> dict:
            result = call("session/prompt", {"sessionId": run.session, "prompt": [{"type": "text", "text": text}]})
            add_usage(result)
            return result

        turn_start, turn_rejected, turn_calls = len(chunks), len(rejected), len(titles)
        result = prompt(launch.resume_prompt or launch.prompt if run.resumed else launch.prompt)
        timed_out = False
        while True:
            # The turn ended. The agent may be waiting on background work, or about to go on by itself:
            # let it. Then, if the goal is still not reached, tell it to carry on, in the same session.
            outcome = settle()
            kind, when = limit_in_reply("".join(chunks[turn_start:]), len(titles) - turn_calls)
            if kind and not launch.reached():  # every turn would say the same: no nudge (design 8.6)
                run.limited, run.resets_at, run.limit_text = kind, when, "".join(chunks[turn_start:]).strip()[:500]
                run.note(f"the account's usage limit was hit ({kind}), said as the reply; not nudged")
                break
            if outcome == "timeout":
                timed_out = True
                run.note(f"timed out after {launch.timeout:.0f}s waiting for the agent")
                break
            if outcome == "cancelled":
                timed_out = cut[0] = True
                run.note("interrupted")
                break
            if outcome == "spinning":
                timed_out = cut[0] = True
                run.note(pulse.why("spinning"))
                break
            if outcome == "gone":
                run.note("the agent exited after its turn")
                break
            if launch.reached() or run.nudges >= launch.max_nudges:
                break
            said = "".join(chunks[turn_start:]).strip()
            if outcome == "waited":
                run.note(f"background work still running but {pulse.why()}; nudging anyway")
                helpers.update(family.alive(helpers))  # long-lived by now: not waited for again
            if len(rejected) > turn_rejected and not said:
                # Observed with agy 1.5.18: after a rejected permission it ends the turn with no text.
                text = NUDGE.format(what="; ".join(rejected[turn_rejected:]))
            elif launch.nudge:
                text = launch.nudge
            else:
                break
            run.nudges += 1
            run.note(f"nudged ({run.nudges}): the turn ended without reaching the goal")
            if "".join(chunks).strip():
                chunks.append("\n\n")  # keep the turns apart in the session's text
            turn_start, turn_rejected, turn_calls = len(chunks), len(rejected), len(titles)
            result = prompt(text)
        run.ok = not timed_out and not run.limited and result.get("stopReason") == "end_turn" and \
            (launch.reached() or not gone[0])
    except Exception as exc:  # a failed session is a result to report, not a crash of the scheduler
        run.error = (run.error + " | " if run.error else "") + str(exc)[:300]
    finally:
        run.text = "".join(chunks).strip()
        interrupted = None
        try:
            try:
                proc.stdin.close()
            except OSError:  # the agent is gone and the pipe with it
                pass
            if not gone[0] and not cut[0]:
                proc.wait(timeout=10)
        except BaseException as exc:  # an interrupt here must not skip the kill below, nor be lost
            interrupted = exc if not isinstance(exc, Exception) else None
        family.kill()  # whatever the session started dies with it, in its group or not
        proc.wait()
        pumper.join(timeout=2)
        if not pumper.is_alive():  # a pipe still held by something that escaped stays with the pump
            try:
                proc.stdout.close()
            except OSError:
                pass
            if raw_file:
                raw_file.close()
        if interrupted is not None:
            raise interrupted
    run.seconds = time.time() - started
    return mark_limit(run)  # a limit fails `session/prompt`, which ends the session at once: never nudged
