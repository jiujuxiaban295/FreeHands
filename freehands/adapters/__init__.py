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

DEFAULTS = {"planner": "agy", "implementer": "dsh", "reviewer": "codex", "researcher": "dsh"}
# Harnesses that can run a researcher with nothing but web search and fetch (design 5.11). Any other would give it
# a shell and the files, so its research is not started.
RESEARCH_HARNESSES = ("dsh", "fake")
# Harnesses whose adapter can load an ended session again by its id (`Launch.resume_session`, design 5.13): ACP
# agents, with `session/load` (verified on agy across processes), and the scripted harness. dsh and Codex can
# resume too, but not through these adapters yet: a session on them starts anew and reads the store.
RESUMABLE = ("agy", "acp", "fake")
# The model and reasoning effort a new home pins for a role on a given harness (`model.<role>` and
# `effort.<role>` in the store's config, in the harness's own naming), so a change to the harness's
# global configuration never changes FreeHands' runs. agy names the thinking level in the model id, so
# it has no separate effort. Codex's own default effort for gpt-6.1-terra is low.
MODELS = {"reviewer": {"codex": codex.DEFAULT_MODEL, "agy": "claude-sonnet-5-5-medium"}}
EFFORTS = {"reviewer": {"codex": codex.DEFAULT_EFFORT}}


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


__all__ = ["DEFAULTS", "EFFORTS", "Launch", "MODELS", "RESEARCH_HARNESSES", "RESUMABLE", "Run", "run"]
