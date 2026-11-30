"""DeepSeek Harness: `dsh headless --json`, MCP server passed with a --patch overlay (verified on
dsh 0.2.2-rc.5). Nothing is written to dsh's own configuration.

A session whose turn ends before its goal is resumed with `--session-id <id>` (verified on
0.2.2-rc.5 for resuming; not together with --patch).

The command line ships inside the desktop app. Its path can be set with FREEHANDS_DSH.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile

from .base import Launch, Run, bare, headless, server_spec

MAC_APP = "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
# A researcher (design 5.11) reads untrusted web pages, so it keeps web search and fetch and nothing else that
# reaches the machine or the person's accounts. A --patch entry naming a plugin's id overrides its fields, so
# `disabled: true` switches it off. Which plugins a session has depends on dsh's version and on the person's own
# dsh configuration (an MCP server they added, a plugin they installed), so the list is read at launch from
# `dsh --profile headless --dump-config`, and everything off this allowlist is switched off:
#   * every `tool-*` plugin but the web, dsh's goal and todo tools, and the executor and pruner they run through;
#   * every MCP client (the person's MCP servers) and every plugin not published by DeepSeek;
#   * the plugins that read the working directory's project instructions and skills.
# Fetching goes through DeepSeek's Fetch API instead of the local fetcher: the local one reaches localhost (the
# FreeHands web server among others), DeepSeek's cannot reach intranet or local addresses. It is billed per fetch
# to the same key. Verified on 0.2.2-rc.5; a session that calls any other tool anyway fails (RESEARCH_TOOLS).
TOOL_KEEP = ("tool-web", "tool-goal", "tool-todo", "tool-executor-native", "tool-result-pruner")
RESEARCH_OFF = ("agent-instructions", "skill", "skill-filesystem", "web-fetch-http", "plugin-manager")
RESEARCH_FETCH = {"id": "web", "config": {"fetchProvider": "deepseek-fetch-api"}}
RESEARCH_TOOLS = ("web_search", "web_fetch", "create_goal", "get_goal", "update_goal", "todo_write")
FORBIDDEN = "used a tool outside web search"


def plugins(launch: Launch) -> list[tuple[str, str]]:
    """(id, name) of every top-level entry in the composed headless configuration, the person's own layer
    included. Raises when dsh cannot say: a researcher is not started on a configuration nobody has read."""
    out = subprocess.run([binary(), "--profile", "headless", "--dump-config"], cwd=launch.cwd, env=launch.env,
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"dsh --dump-config failed ({out.returncode}): {out.stderr.strip()[-300:]}")
    entries, current = [], None
    for line in out.stdout.splitlines():
        m = re.match(r"^- id: ['\"]?([^'\"\s]+)", line)
        if m:
            current = [m.group(1), ""]
            entries.append(current)
            continue
        m = re.match(r"^  name: ['\"]?([^'\"]+)", line)
        if m and current is not None and not current[1]:
            current[1] = m.group(1).strip()
    if not any(e[0] == "tool-web" for e in entries):
        raise RuntimeError("dsh's configuration has no tool-web plugin; it cannot research")
    return [tuple(e) for e in entries]


def research_patch(entries: list[tuple[str, str]]) -> list[dict]:
    """Switch off everything a researcher must not have (see TOOL_KEEP)."""
    off = []
    for pid, name in entries:
        if (pid.startswith("tool-") and pid not in TOOL_KEEP) or pid in RESEARCH_OFF or \
                name == "@deepseek-ai/dsh-mcp-client" or not name.startswith("@deepseek-ai/"):
            off.append({"id": pid, "disabled": True})
    return off + [RESEARCH_FETCH]


def research_parse(code: int, events: list[dict], stderr: str, timed_out: bool) -> Run:
    """parse(), and a session that called anything but its web tools and its own onto tools fails."""
    run = parse(code, events, stderr, timed_out)
    other = sorted({str(e.get("tool")) for e in events if e.get("type") == "tool_call" and
                    str(e.get("tool")) not in RESEARCH_TOOLS and not str(e.get("tool")).startswith("mcp__onto__")})
    if other:
        run.ok = False
        run.note(f"{FORBIDDEN}: " + ", ".join(other)[:200])
    return run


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
    research = launch.purpose == "research"
    if research:
        patch += research_patch(plugins(launch))
    folder = os.path.dirname(launch.raw_path) if launch.raw_path else tempfile.gettempdir()
    fd, patch_path = tempfile.mkstemp(prefix="dsh-patch-", suffix=".yml", dir=folder)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(patch, f)  # JSON is valid YAML, which is what --patch reads
    base = [binary(), "headless", "--patch", patch_path, "--json"]
    try:
        return headless(launch, "dsh", [*base, launch.prompt],
                        lambda session, text: [*base, "--session-id", session, text],
                        research_parse if research else parse)
    finally:
        os.unlink(patch_path)  # it holds the session token
