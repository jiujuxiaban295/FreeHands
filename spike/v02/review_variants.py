"""Replay variants for the two questions of 2026-11-28 evening, with today's tools and store (no gate):

  tmp_only      today's prompt; the reviewer's sandbox lets tests write a temp directory
  prompt_only   read-only as today; the prompt says not to hunt for extreme edge cases
  tmp_prompt    both

The sandbox: instead of `-s read-only`, a Codex permissions profile that reads everything and writes
only a temp directory of the session's own, with TMPDIR pointing at it. The worktree under review
stays read-only (checked without a model in sandbox_probe.py). Each variant is a module object built
here so replay_review.py can import it by name: `review_variants:tmp_only` etc.
"""

from __future__ import annotations

import os
import types

from freehands import prompts

PROBE = "and probe edge cases yourself."
# freehands/ now ships the realistic wording (M4.5); the baseline variants rebuild the old prompt from it.
BASE = prompts.REVIEW if PROBE in prompts.REVIEW else prompts.REVIEW.replace(prompts.REALISTIC, PROBE)
assert PROBE in BASE
REALISTIC = (
    "and probe the cases a real user of this requirement runs into, including imperfect input such as "
    "hand-edited files, stray quotes, missing values, long or non-ASCII names and empty input. Read each check as "
    "the person who asked for the work meant it, not to the letter. Do not hunt for extreme inputs no user of this "
    "project would give: numbers with dozens of digits, exponents in the hundreds, values repeated thousands of "
    "times, control characters in names, the limits of the language runtime, objects built to break code. Problems "
    "that only such inputs show are not defects; do not report them. One root cause, one defect. If realistic use "
    "violates no check, approve.")
PROMPT_REALISTIC = BASE.replace(PROBE, REALISTIC)


def _variant(prompt: str, tmp: bool) -> types.SimpleNamespace:
    return types.SimpleNamespace(PROMPT=prompt, TMP_WRITABLE=tmp)


tmp_only = _variant(BASE, True)
prompt_only = _variant(PROMPT_REALISTIC, False)
tmp_prompt = _variant(PROMPT_REALISTIC, True)


def sandbox_args(tmp_dir: str) -> list[str]:
    """Codex arguments for a reviewer that may write only `tmp_dir` (replaces `-s read-only`)."""
    path = os.path.abspath(tmp_dir)
    return ["-c", f'permissions.review.filesystem={{":root"="read","{path}"="write"}}',
            "-c", 'default_permissions="review"']
