"""Model-free check of the reviewer sandbox: run a project's tests, and try to change the code, under
Codex's own sandbox (`codex sandbox`), today's way (`read-only`) and with the profile from
review_variants.py (read everything, write only a temp directory of the session's own).

Run:  python3 spike/v02/sandbox_probe.py <a review worktree> [test command...]
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from review_variants import sandbox_args  # noqa: E402

WRITE = ("python3 -c \"import pathlib; p = pathlib.Path('freehands_probe.txt'); p.write_text('x'); print('WROTE')\"; "
         "echo tamper >> README.md 2>/dev/null && echo APPENDED; rm -f freehands_probe.txt")


def sandboxed(tree: str, args: list[str], cmd: str, env: dict | None = None) -> str:
    profile = ["-P", "review"] if any("default_permissions" in a for a in args) else []
    proc = subprocess.run(["codex", "sandbox", *args, *profile, "--", "/bin/sh", "-c", cmd], cwd=tree,
                          capture_output=True, text=True, env=env, timeout=600)
    out = proc.stdout + proc.stderr
    if "required arguments were not provided" in out or "Usage: codex sandbox" in out:
        raise SystemExit(f"codex sandbox did not run the command:\n{out}")
    return out


def summary(out: str) -> str:
    m = re.findall(r"Ran (\d+) tests?.*?\n\s*\n?(OK.*|FAILED \([^)]*\))", out, re.S)
    return "; ".join(f"ran {n}, {r.strip()}" for n, r in m) or out.strip()[-200:]


def main() -> None:
    tree = os.path.abspath(sys.argv[1])
    tests = " ".join(sys.argv[2:]) or "python3 -B -m unittest discover -q 2>&1"
    before = subprocess.run(["git", "-C", tree, "status", "--porcelain"], capture_output=True, text=True).stdout
    print("tree:", tree)
    print("  read-only  tests:", summary(sandboxed(tree, ["-c", 'sandbox_mode="read-only"'], tests)))
    print("  read-only  write:", "blocked" if "WROTE" not in (o := sandboxed(tree, ["-c", 'sandbox_mode="read-only"'], WRITE))
          and "APPENDED" not in o else "WRITTEN")
    tmp = tempfile.mkdtemp(prefix="fh-review-tmp-", dir=os.path.dirname(tree))
    env = {**os.environ, "TMPDIR": tmp + "/"}
    print("  temp-only  tests:", summary(sandboxed(tree, sandbox_args(tmp), tests, env)))
    o = sandboxed(tree, sandbox_args(tmp), WRITE, env)
    print("  temp-only  write:", "blocked" if "WROTE" not in o and "APPENDED" not in o else "WRITTEN")
    after = subprocess.run(["git", "-C", tree, "status", "--porcelain"], capture_output=True, text=True).stdout
    print("  worktree unchanged:", before == after)
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
