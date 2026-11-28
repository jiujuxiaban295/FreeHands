"""Replay variant: the store half of the gate alone (limits_server.py) with today's reviewer prompt, as if
the reviewer ignored the new prompt sentences. Shows what the store rules do by themselves."""

from freehands import prompts
from known_limits import SERVER  # noqa: F401  (the same gated server)

PROMPT = prompts.REVIEW
