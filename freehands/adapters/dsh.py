"""DeepSeek Harness: `dsh headless --json`, MCP server passed with a --patch overlay (verified on
dsh 0.2.2-rc.5). Nothing is written to dsh's own configuration.

A session whose turn ends before its goal is resumed with `--session-id <id>` (verified on
0.2.2-rc.5 for resuming; not together with --patch).

The command line ships inside the desktop app. Its path can be set with FREEHANDS_DSH.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile

from .base import Launch, Run, bare, headless, server_spec

MAC_APP = "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"


def binary() -> str:
    if os.environ.get("FREEHANDS_DSH"):
        return os.environ["FREEHANDS_DSH"]
    if os.path.exists(MAC_APP):
        return MAC_APP
    return shutil.which("dsh") or "dsh"


def parse(code: int, events: list[dict], stderr: str, timed_out: bool) -> Run:
    run = Run("dsh", code == 0 and not timed_out)
    pending: dict[str, str] = {}
    final_seen = False
    for event in events:
        kind = event.get("type")
        if kind == "session":
            run.session = event.get("sessionId")
        elif kind == "tool_call":
            pending[event.get("callId")] = event.get("tool", "?")
        elif kind == "tool_result":
            name = pending.pop(event.get("callId"), "?")
            if name.startswith("mcp__onto__"):
                failed = event.get("status") != "completed" or str(event.get("result", "")).startswith(
                    ("Refused", "Bad arguments", "Error:", "`"))
                run.tools.append((bare(name), not failed))
        elif kind == "status" and event.get("phase") == "step_end":
            usage = event.get("usage") or {}
            run.tokens_in += usage.get("inputTokens", 0) + usage.get("cacheReadTokens", 0)
            run.tokens_cached += usage.get("cacheReadTokens", 0)
            run.tokens_out += usage.get("outputTokens", 0)
        elif kind == "final":
            final_seen = True
            run.text = event.get("text", "")
            reason = event.get("reason") or {}
            if reason.get("kind") != "completed":
                run.ok = False
                run.error = "final reason: " + json.dumps(reason, ensure_ascii=False)[:300]
    if timed_out:
        run.error = "cut off by FreeHands"
    elif code != 0:
        tail = stderr.strip()[-500:]
        run.error = " | ".join(x for x in (run.error, tail) if x) or f"exit code {code}"
    elif not final_seen:
        run.ok = False
        run.error = "no final event; stderr: " + stderr[-400:]
    return run


def run(launch: Launch) -> Run:
    command, args = server_spec()
    patch = [{"insert": [{"id": "mcp-onto", "name": "@deepseek-ai/dsh-mcp-client",
                          "config": {"serverName": "onto", "transport": "stdio", "command": command,
                                     "args": args, "env": launch.mcp_env, "startupTimeoutMs": 20000,
                                     "failOnStartupError": True}}]}]
    folder = os.path.dirname(launch.raw_path) if launch.raw_path else tempfile.gettempdir()
    fd, patch_path = tempfile.mkstemp(prefix="dsh-patch-", suffix=".yml", dir=folder)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(patch, f)  # JSON is valid YAML, which is what --patch reads
    base = [binary(), "headless", "--patch", patch_path, "--json"]
    try:
        return headless(launch, "dsh", [*base, launch.prompt],
                        lambda session, text: [*base, "--session-id", session, text], parse)
    finally:
        os.unlink(patch_path)  # it holds the session token
