"""Replay variant: the "known limits" gate (limits_server.py) and the reviewer prompt that goes with it."""

import os

from review_variants import BASE  # the reviewer prompt as it was before M4.5

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "limits_server.py")

PROMPT = BASE + (
    " For every defect, fill `trigger` with the exact input that shows it, as a user of this project would give it: "
    "a call of the task's public interface with literal values, a command line, or file content; and set `who_hits` "
    "to say who would give that input. Look for what a real user of this requirement runs into, including imperfect "
    "input such as hand-edited files, stray quotes, missing values, long or non-ASCII names and empty input. Inputs "
    "beyond ordinary use (numbers with more than 25 digits, exponents beyond 300, a value repeated thousands of "
    "times, control characters in names, runtime limits, objects built to break code) are recorded as known limits "
    "and never block; do not search for them. If get_task lists `known_limits`, do not file them again, nor the same "
    "kind of input on another code path. One root cause, one defect. When nothing blocks, approve, even if you "
    "recorded known limits.")
