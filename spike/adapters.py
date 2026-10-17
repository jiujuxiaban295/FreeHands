"""Adapters: start one harness session, attach the ontology MCP server, return a normalized report.

Each harness names tools and shapes its events differently; everything above this file sees
only `Run`. Three ways in, all verified against the installed versions:

    codex   `codex exec --json`, MCP server passed with -c overrides         (codex-cli 0.172.0)
    dsh     `dsh headless --json`, MCP server passed with a --patch overlay  (dsh 0.2.2-rc.5)
    agy     `agy acp`, MCP server passed in ACP `session/new`                (agy 1.5.18)

Nothing is written to any harness's own configuration.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "onto", "mcp_server.py")
DSH = "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
TIMEOUT_S = 600


@dataclass
class Run:
    harness: str
    ok: bool
    text: str = ""
    session: str | None = None
    seconds: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    tools: list[tuple[str, bool]] = field(default_factory=list)  # (bare tool name, succeeded)
    error: str = ""

    def onto_calls(self) -> list[str]:
        return [f"{name}{'' if ok else '✗'}" for name, ok in self.tools]


def _bare(name: str) -> str:
    """mcp__onto__get_task (dsh) and mcp_onto_get_task (agy) -> get_task."""
    for prefix in ("mcp__onto__", "mcp_onto_"):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


def _lines(cmd: list[str], cwd: str, raw_path: str | None):
    """Run `cmd`, yield its stdout lines parsed as JSON, and keep the raw stream on disk."""
    proc = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_S)
    if raw_path:
        with open(raw_path, "w", encoding="utf-8") as raw:
            raw.write(proc.stdout)
            raw.write("\n--- stderr ---\n" + proc.stderr[-4000:])
    events = []
    for line in proc.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    return proc.returncode, events, proc.stderr


def run_codex(cwd: str, env: dict, prompt: str, *, raw: str | None = None) -> Run:
    """Codex as a read-only reviewer: it can run commands but cannot change files."""
    toml_env = "{" + ",".join(f'{k}={json.dumps(v)}' for k, v in env.items()) + "}"
    cmd = ["codex", "exec", "--json", "-s", "read-only", "--skip-git-repo-check", "-C", cwd,
           "-c", f"mcp_servers.onto.command={json.dumps(sys.executable)}",
           "-c", f"mcp_servers.onto.args={json.dumps([SERVER])}",
           "-c", f"mcp_servers.onto.env={toml_env}", prompt]
    started = time.time()
    code, events, stderr = _lines(cmd, cwd, raw)
    run = Run("codex", code == 0, seconds=time.time() - started)
    for event in events:
        item = event.get("item") or {}
        if event.get("type") == "thread.started":
            run.session = event.get("thread_id")
        elif event.get("type") == "item.completed" and item.get("type") == "mcp_tool_call":
            run.tools.append((item.get("tool", "?"), item.get("status") == "completed" and not item.get("error")))
        elif event.get("type") == "item.completed" and item.get("type") == "agent_message":
            run.text = item.get("text", "")
        elif event.get("type") == "turn.completed":
            usage = event.get("usage") or {}
            run.tokens_in += usage.get("input_tokens", 0)
            run.tokens_out += usage.get("output_tokens", 0)
        elif event.get("type") in ("turn.failed", "error"):
            run.ok, run.error = False, json.dumps(event, ensure_ascii=False)[:300]
    if code != 0 and not run.error:
        run.error = stderr[-300:]
    return run


def run_dsh(cwd: str, env: dict, prompt: str, *, patch_path: str, raw: str | None = None) -> Run:
    """DeepSeek Harness as the implementer: writes files and runs commands inside `cwd`."""
    patch = [{"insert": [{"id": "mcp-onto", "name": "@deepseek-ai/dsh-mcp-client",
                          "config": {"serverName": "onto", "transport": "stdio", "command": sys.executable,
                                     "args": [SERVER], "env": env, "startupTimeoutMs": 20000,
                                     "failOnStartupError": True}}]}]
    with open(patch_path, "w", encoding="utf-8") as f:
        json.dump(patch, f)  # JSON is valid YAML, which is what --patch reads
    started = time.time()
    code, events, stderr = _lines([DSH, "headless", "--patch", patch_path, "--json", prompt], cwd, raw)
    run = Run("dsh", code == 0, seconds=time.time() - started)
    pending: dict[str, str] = {}
    for event in events:
        kind = event.get("type")
        if kind == "session":
            run.session = event.get("sessionId")
        elif kind == "tool_call":
            pending[event.get("callId")] = event.get("tool", "?")
        elif kind == "tool_result":
            name = pending.pop(event.get("callId"), "?")
            if name.startswith("mcp__onto__"):
                failed = event.get("status") != "completed" or str(event.get("result", "")).startswith(("Refused", "Bad arguments"))
                run.tools.append((_bare(name), not failed))
        elif kind == "status" and event.get("phase") == "step_end":
            usage = event.get("usage") or {}
            run.tokens_in += usage.get("inputTokens", 0) + usage.get("cacheReadTokens", 0)
            run.tokens_out += usage.get("outputTokens", 0)
        elif kind == "final":
            run.text = event.get("text", "")
            run.ok = run.ok and (event.get("reason") or {}).get("kind") == "completed"
    if code != 0:
        run.error = stderr[-300:]
    return run


def run_acp(agent_cmd: list[str], cwd: str, env: dict, prompt: str, *, harness: str = "agy",
            allow_kinds: tuple[str, ...] = ("read",), raw: str | None = None) -> Run:
    """Any ACP agent. Permission requests come back here and are answered by policy, not by a human:
    ontology tools and read-only tools are allowed once; everything else is rejected."""
    proc = subprocess.Popen(agent_cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, bufsize=1)
    inbox: queue.Queue = queue.Queue()
    raw_file = open(raw, "w", encoding="utf-8") if raw else None

    def pump():
        for line in proc.stdout:
            if raw_file:
                raw_file.write(line)
            try:
                inbox.put(json.loads(line))
            except ValueError:
                pass
        inbox.put(None)

    threading.Thread(target=pump, daemon=True).start()
    run = Run(harness, False)
    started, deadline = time.time(), time.time() + TIMEOUT_S
    chunks: list[str] = []
    titles: dict[str, str] = {}
    rejected: list[str] = []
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
        allowed = "onto" in title or call.get("kind") in allow_kinds
        wanted = "allow_once" if allowed else "reject_once"
        if not allowed:
            rejected.append(title)
        option = next((o for o in params.get("options") or [] if o.get("kind") == wanted), None)
        outcome = {"outcome": "selected", "optionId": option["optionId"]} if option else {"outcome": "cancelled"}
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})

    def update(params):
        u = params.get("update") or {}
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            chunks.append((u.get("content") or {}).get("text", ""))
        elif kind == "tool_call":
            titles[u.get("toolCallId")] = u.get("title") or ""
        elif kind == "tool_call_update" and u.get("status") in ("completed", "failed"):
            title = (u.get("title") or titles.get(u.get("toolCallId"), "")).replace("Run ", "")
            if "onto" in title:
                run.tools.append((_bare(title), u.get("status") == "completed"))

    def call(method, params):
        counter[0] += 1
        rid = counter[0]
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = inbox.get(timeout=max(0.1, deadline - time.time()))
            if msg is None:
                raise RuntimeError(f"agent exited during {method}")
            if "method" in msg and "id" in msg:
                answer(msg)
            elif msg.get("method") == "session/update":
                update(msg.get("params") or {})
            elif msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {json.dumps(msg['error'], ensure_ascii=False)[:300]}")
                return msg.get("result") or {}

    try:
        call("initialize", {"protocolVersion": 1, "clientInfo": {"name": "onto-scheduler", "version": "0.0.1"},
                            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                                   "terminal": False}})
        session = call("session/new", {"cwd": os.path.abspath(cwd), "mcpServers": [
            {"name": "onto", "command": sys.executable, "args": [SERVER],
             "env": [{"name": k, "value": v} for k, v in env.items()]}]})
        run.session = session.get("sessionId")
        result = call("session/prompt", {"sessionId": run.session, "prompt": [{"type": "text", "text": prompt}]})
        usage = result.get("usage") or {}
        run.tokens_in = usage.get("inputTokens", 0) + usage.get("cachedReadTokens", 0)
        run.tokens_out = usage.get("outputTokens", 0)
        if rejected and not "".join(chunks).strip():
            # Observed with agy 1.5.18: after a rejected permission it ends the turn with no text.
            # Tell it once, in the same session, that the refusal is policy and it should go on.
            nudge = ("The system did not allow this action, by policy: " + "; ".join(rejected) + ". This is not an "
                     "error and will not change. Finish your task without it, using only what you were allowed to do.")
            run.error = f"nudged once after rejected permission: {rejected}"
            result = call("session/prompt", {"sessionId": run.session, "prompt": [{"type": "text", "text": nudge}]})
            usage = result.get("usage") or {}
            run.tokens_in += usage.get("inputTokens", 0) + usage.get("cachedReadTokens", 0)
            run.tokens_out += usage.get("outputTokens", 0)
        run.ok = result.get("stopReason") == "end_turn"
        run.text = "".join(chunks).strip()
    except Exception as exc:  # a failed session is a result to report, not a crash of the spike
        run.error = str(exc)[:300]
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        if raw_file:
            raw_file.close()
    run.seconds = time.time() - started
    return run
