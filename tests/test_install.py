"""install.sh, the one-line installer. It is run as `curl … | bash`, most often by macOS's own bash 3.2 in a
Chinese locale. There, a variable written right before a Chinese character (`$v（`) is read as a longer name
(bash takes the character's bytes as part of it) and `set -u` stops the script: the first release did exactly
that. So every variable before a non-ASCII character is braced, and the plan is run under that locale."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "install.sh")


class Installer(unittest.TestCase):
    def test_no_variable_runs_into_a_chinese_character(self):
        with open(SCRIPT, encoding="utf-8") as f:
            bad = [f"{n}: {line.strip()}" for n, line in enumerate(f, 1)
                   if re.search(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]", line)]
        self.assertEqual(bad, [], "write ${name} before a non-ASCII character")

    def test_the_plan_runs_through_under_macos_bash_in_a_chinese_locale(self):
        bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash")
        tmp = tempfile.mkdtemp(prefix="fh-install-")
        try:
            home, bin_dir = os.path.join(tmp, "home"), os.path.join(tmp, "bin")
            os.makedirs(home)
            os.makedirs(bin_dir)
            for tool in ("git", "curl", "grep", "head", "sed", "uname"):  # a bare machine: nothing else on PATH
                found = shutil.which(tool)
                if found:
                    os.symlink(found, os.path.join(bin_dir, tool))
            env = {"HOME": home, "PATH": f"{bin_dir}:/usr/bin:/bin", "TERM": "dumb", "LANG": "zh_CN.UTF-8",
                   "LC_ALL": "zh_CN.UTF-8", "_FH_SEARCH_DIRS": os.path.join(home, ".local", "bin")}
            run = subprocess.run([bash, SCRIPT, "--dry-run"], env=env, capture_output=True, text=True, timeout=120,
                                 stdin=subprocess.DEVNULL)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        out = run.stdout + run.stderr
        self.assertNotIn("unbound variable", out)
        self.assertEqual(run.returncode, 0, out)
        self.assertIn("以上只是计划，什么都没装", out)
        self.assertIn("uv tool install", out, "it got as far as installing FreeHands itself")


if __name__ == "__main__":
    unittest.main()
