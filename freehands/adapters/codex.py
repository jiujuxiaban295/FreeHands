"""Codex CLI: `codex exec --json`, MCP server passed with -c overrides (verified on codex-cli 0.172.0).
Nothing is written to Codex's own configuration, and since 2026-12-03 nothing of the person's own is read from
it either (ISOLATION below); the login is kept.

A session whose turn ends before its goal is resumed with `codex exec ... resume <thread id>
<nudge>`. Resuming was verified on 0.172.0; this exact flag order with -c overrides was not.
"""

from __future__ import annotations

import json
import os

from .base import Launch, Run, bare, headless, server_spec


# A FreeHands session must not depend on what the person set up for their own Codex use (v0.12, decision 17 in
# docs/v0.12-directions.md; the person agreed on 2026-12-03 to switch off memories and plugins). Started as
# before, a one-line prompt in an empty folder saw 22 MCP tool namespaces (the person's connected apps among
# them: mail, calendar, contacts, drive), 57 skills, a memory section and their global instructions, in 25.7k
# input tokens; with these flags, 3 namespaces, 10 skills and no memories, in 14.6k (codex-cli 0.172.0, three
# short runs by the session that asked for this). `--ignore-user-config` keeps the login, which comes from
# CODEX_HOME, and the `-c` overrides below still apply on top of it.
# Still on, with no switch found: the skills the person installed themselves and their global
# ~/.codex/AGENTS.md (`features.skip_host_skill_discovery` and `project_doc_max_bytes=0` changed nothing).
# A separate CODEX_HOME would cut those too, but risks the person's login: not done.
ISOLATION = ["--ignore-user-config", "--ignore-rules",
             "-c", "features.memories=false", "-c", "features.plugins=false", "-c", "features.chronicle=false",
             "-c", "features.hooks=false", "-c", "features.apps=false"]
# `--ignore-user-config` drops the person's default model and effort with the rest, so one is always passed:
# what the role's configuration names (`model.<role>`, `effort.<role>`), or these. They are what a new home pins
# for a Codex reviewer (adapters.MODELS, EFFORTS); Codex's own default effort for this model is low.
DEFAULT_MODEL = "gpt-6.1-terra"
DEFAULT_EFFORT = "medium"


def toml(value) -> str:  # TOML rejects the surrogate pairs json.dumps uses for characters past U+FFFF
    return json.dumps(value, ensure_ascii=False)


def sandbox(launch: Launch) -> list[str]:
    """A writer gets the workspace. A read-only session with a temp directory of its own reads
    everything and writes only there, so tests that need temp files run while the code under review
    stays untouched (design 7.3, 8.1; verified in spike/v02/sandbox_probe.py). Codex refuses `-s`
    together with a permissions profile, so it is one or the other. Never all of /tmp: a home kept
    under /tmp would make the review worktree writable with it."""
    if launch.writable:
        return ["-s", "workspace-write"]
    if launch.tmp_dir:
        path = os.path.abspath(launch.tmp_dir)
        return ["-c", f'permissions.review.filesystem={{":root"="read",{toml(path)}="write"}}',
                "-c", 'default_permissions="review"']
    return ["-s", "read-only"]


def _base(launch: Launch) -> list[str]:
    command, args = server_spec()
    toml_env = "{" + ",".join(f"{k}={toml(v)}" for k, v in launch.mcp_env.items()) + "}"
    return ["codex", "exec", "--json", *ISOLATION, *sandbox(launch), "-m", launch.model or DEFAULT_MODEL,
            "-c", f"model_reasoning_effort={toml(launch.effort or DEFAULT_EFFORT)}",
            "--skip-git-repo-check", "-C", launch.cwd,
            "-c", f"mcp_servers.onto.command={toml(command)}",
            "-c", f"mcp_servers.onto.args={toml(args)}",
            "-c", f"mcp_servers.onto.env={toml_env}"]


def parse(code: int, events: list[dict], stderr: str, timed_out: bool) -> Run:
    run = Run("codex", code == 0 and not timed_out)
    for event in events:
        item = event.get("item") or {}
        kind = event.get("type")
        if kind == "thread.started":
            run.session = event.get("thread_id")
        elif kind == "item.completed" and item.get("type") == "mcp_tool_call" and item.get("server", "onto") == "onto":
            run.tools.append((bare(item.get("tool", "?")), item.get("status") == "completed" and not item.get("error")))
        elif kind == "item.completed" and item.get("type") == "agent_message":
            run.text = item.get("text", "")
        elif kind == "turn.completed":
            usage = event.get("usage") or {}
            run.tokens_in += usage.get("input_tokens", 0)
            run.tokens_cached += usage.get("cached_input_tokens", 0)
            run.tokens_out += usage.get("output_tokens", 0)
        elif kind in ("turn.failed", "error"):
            run.ok, run.error = False, json.dumps(event, ensure_ascii=False)[:500]
    if timed_out:
        run.error = "cut off by FreeHands"
    elif code != 0 and not run.error:
        run.error = stderr[-500:]
    elif run.ok and not run.text:
        run.error = "the turn ended without a final message"
    return run


def run(launch: Launch) -> Run:
    base = _base(launch)
    return headless(launch, "codex", [*base, launch.prompt],
                    lambda session, text: [*base, "resume", session, text], parse)
