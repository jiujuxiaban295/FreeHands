"""Adapters: start one harness session with the ontology MCP server attached, return a `Run`.

Which harness plays which role is configuration (`harness.<role>` in the store's config):

    codex          Codex CLI                        default reviewer
    dsh            DeepSeek Harness, headless       default implementer
    agy            Antigravity CLI over ACP         default planner
    acp:<command>  any other ACP agent, e.g. `acp:dsh acp`
    fake:<module:function>   a scripted harness with no model, for tests
"""

from __future__ import annotations

import shlex

from . import acp, codex, dsh, fake
from .base import Launch, Run

DEFAULTS = {"planner": "agy", "implementer": "dsh", "reviewer": "codex"}


def run(spec: str, launch: Launch) -> Run:
    kind, _, rest = spec.partition(":")
    if kind == "codex":
        return codex.run(launch)
    if kind == "dsh":
        return dsh.run(launch)
    if kind == "agy":
        return acp.run(launch, ["agy", "acp"], "agy")
    if kind == "acp":
        cmd = shlex.split(rest)
        return acp.run(launch, cmd, cmd[0])
    if kind == "fake":
        return fake.run(launch, rest)
    raise ValueError(f"unknown harness `{spec}`")


__all__ = ["DEFAULTS", "Launch", "Run", "run"]
