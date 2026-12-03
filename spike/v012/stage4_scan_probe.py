"""Stage 4 probe (2026-12-03): one real Codex scan through FreeHands' own scheduler, store and adapter.

The spike (E1) ran its scan by hand: the conversation and the planner's reading were pasted into the prompt, and
the report was Codex's last message. Stage 4 does it the product's way, and this probe checks that way once with
a real Codex (so it costs tokens):

1. The prompt is fixed text. Codex reads the conversation and the planner's reading through the `onto` tools
   (get_requirement), exactly as the store keeps them.
2. Codex hands the report in with one report_scan call, in four sections, within their length limits.
3. The report says what the scan is for. The throwaway project below holds four things a plan would need and a
   planner that sees no code could not know, and the planner's reading departs from the person's words in one
   place and is silent in another:
     - registering a language twice raises (a trap for the most direct way of writing a test)
     - a test lists every language (it must change with the feature)
     - the command line refuses a language that is not registered before any fallback could run
     - a document says only English is there
     - the reading says an unknown language is an error; the person said to fall back to English

The planner's turns are written here, not by a model: only the scan session runs a harness.

    python3 spike/v012/stage4_scan_probe.py [--reviewer codex] [OUT.json]

`--reviewer fake:tests.scenarios:reviewer` runs the same steps with the scripted harness, for nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from freehands.home import init_home  # noqa: E402
from freehands.scheduler import SYS, Scheduler, open_home  # noqa: E402

FILES = {
    "README.md": "# greeter\n\nA tiny command that greets. See docs/usage.md.\n",
    "pyproject.toml": ('[project]\nname = "greeter"\nversion = "0.1.0"\n\n[tool.mypy]\nstrict = true\n'
                       'files = ["greeter"]\n'),
    "run-tests": "#!/bin/sh\n# the project's checks: types first, then the tests\nset -e\nmypy\npython3 -m unittest discover -s tests\n",
    "greeter/__init__.py": "",
    "greeter/registry.py": (
        '"""The languages the command speaks."""\n\n_GREETINGS: dict[str, str] = {}\n\n\n'
        'def register(code: str, greeting: str) -> None:\n'
        '    """Add a language. Registering a code twice is a programming error."""\n'
        '    if code in _GREETINGS:\n        raise ValueError(f"language {code!r} is registered already")\n'
        '    _GREETINGS[code] = greeting\n\n\n'
        'def languages() -> list[str]:\n    return sorted(_GREETINGS)\n\n\n'
        'def greeting(code: str) -> str:\n    return _GREETINGS[code]\n'),
    "greeter/en.py": 'from greeter.registry import register\n\nregister("en", "hello")\n',
    "greeter/cli.py": (
        'import argparse\n\nfrom greeter import en  # noqa: F401  (registers English)\n'
        'from greeter.registry import greeting, languages\n\n\n'
        'def main(argv: list[str] | None = None) -> int:\n'
        '    parser = argparse.ArgumentParser(prog="greet")\n'
        '    parser.add_argument("--lang", default="en", choices=languages())\n'
        '    args = parser.parse_args(argv)\n    print(greeting(args.lang))\n    return 0\n'),
    "tests/__init__.py": "",
    "tests/test_registry.py": (
        'import unittest\n\nfrom greeter import cli  # noqa: F401\nfrom greeter.registry import languages, register\n\n'
        'EXPECTED = ["en"]  # every language the command speaks\n\n\n'
        'class Registry(unittest.TestCase):\n'
        '    def test_languages(self) -> None:\n        self.assertEqual(languages(), EXPECTED)\n\n'
        '    def test_a_code_is_registered_once(self) -> None:\n'
        '        with self.assertRaises(ValueError):\n            register("en", "hi")\n'),
    "docs/usage.md": "# Usage\n\n    greet --lang en\n\nOnly English is available. `--lang` takes `en`.\n",
}
REQ = "让 greet 支持法语：`greet --lang fr` 输出 bonjour。英语的问候不要动。"
ASKED = "法语的问候用正式的 bonjour 还是随意的 salut？另外，传了一个不支持的语言时，你希望怎么处理？"
ANSWER = "用正式的 bonjour。传了不支持的语言时不要报错，退回英语的问候。"
READING = ("给 greet 命令加上法语：`greet --lang fr` 输出 bonjour（正式的问候）。英语的问候保持不变。"
           "传入不支持的语言时，命令报错并以非零状态退出。")
PLANTED = {"registering twice raises": ["registered already", "ValueError", "重复"],
           "a test lists every language": ["EXPECTED"],
           "the command line refuses an unknown language first": ["choices"],
           "a document says only English": ["usage.md"],
           "the project's own checks": ["mypy", "run-tests"]}


def main() -> int:
    args = sys.argv[1:]
    reviewer = "codex"
    if "--reviewer" in args:
        i = args.index("--reviewer")
        reviewer = args[i + 1]
        del args[i:i + 2]
    out_path = args[0] if args else os.path.join(ROOT, "spike/v012/results/stage4-scan-probe.json")
    tmp = tempfile.mkdtemp(prefix="fh-stage4-probe-")
    repo, home = os.path.join(tmp, "repo"), os.path.join(tmp, "home")
    for path, body in FILES.items():
        full = os.path.join(repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(body)
    env = {**os.environ, "GIT_AUTHOR_NAME": "probe", "GIT_AUTHOR_EMAIL": "probe@example.invalid",
           "GIT_COMMITTER_NAME": "probe", "GIT_COMMITTER_EMAIL": "probe@example.invalid"}
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"], ["git", "commit", "-q", "-m", "greeter"]):
        subprocess.run(cmd, cwd=repo, check=True, env=env)
    init_home(home, repo, None, {"planner": None, "implementer": None, "reviewer": reviewer, "researcher": None})
    store, paths = open_home(home)
    sched = Scheduler(store, paths)

    # The conversation, and the planner's reading: the planner's part is written here, not by a model.
    store.act("human", "human", "submit_requirement", text=REQ)
    store.act("agy", "planner", "get_requirement", requirement_id="R-1")
    store.act("agy", "planner", "reply", requirement_id="R-1", kind="ask", text=ASKED)
    store.act("human", "human", "say", requirement_id="R-1", text=ANSWER)
    store.act("agy", "planner", "get_requirement", requirement_id="R-1")
    store.act("agy", "planner", "reply", requirement_id="R-1", kind="settled", reading=READING)

    # The scan, as step_scan runs it: begun by the system, in the review worktree at main, read-only.
    begun = store.act(*SYS, "begin_scan", requirement_id="R-1")
    sched.review_at_main("R-1")
    run = sched.session("R-1", None, "reviewer", "scan", paths.review_for("R-1"))
    s = store.sessions("R-1")[-1]
    scan = store.scan("R-1")
    calls = [(e["action"], bool(e["ok"]), json.loads(e["detail"]).get("refused", "")[:200])
             for e in store.events() if e["session"] == s["n"]]
    commands = []
    raws = sorted(os.listdir(paths.raw)) if os.path.isdir(paths.raw) else []
    for name in raws:
        with open(os.path.join(paths.raw, name), encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    item = (json.loads(line).get("item") or {})
                except ValueError:
                    continue
                if item.get("type") == "command_execution" and item.get("command"):
                    commands.append(item["command"][:200])
    commands = list(dict.fromkeys(commands))
    report = {k: scan[k] for k in ("asked", "code", "decide", "departs")}
    whole = "\n".join(v or "" for v in report.values())
    result = {
        "harness": reviewer, "version": subprocess.run([reviewer.split(":")[0], "--version"], capture_output=True,
                                                       text=True).stdout.strip() if reviewer == "codex" else "",
        "model": store.config("model.reviewer"), "effort": store.config("effort.reviewer"),
        "requirement": REQ, "conversation": [(t["who"], t["kind"], t["text"]) for t in store.turns("R-1")],
        "planner_reading": READING, "begun": begun,
        "session": {"ok": bool(s["ok"]), "seconds": round(s["seconds"] or 0, 1), "tokens_in": s["tokens_in"],
                    "tokens_cached": s["tokens_cached"], "tokens_out": s["tokens_out"], "error": s["error"],
                    "store_calls": calls, "commands": commands, "final_text": (s["final_text"] or "")[:300]},
        "scan": {"status": scan["status"], "note": scan["note"], "chars": {k: len(v or "") for k, v in report.items()},
                 "report": report},
        "as_the_planner_reads_it": store.act("agy", "planner", "get_scan", requirement_id="R-1"),
        "verdict": {
            "handed_in_with_one_report_scan_call": [a for a, ok, _ in calls if ok] == ["get_requirement", "report_scan"],
            "no_refused_call": all(ok for _, ok, _ in calls),
            "found": {what: any(word in whole for word in words) for what, words in PLANTED.items()},
            "caught_the_reading_departing_from_the_person": "退回英语" in (report["departs"] or ""),
            "the_repository_is_unchanged": subprocess.run(["git", "status", "--porcelain"], cwd=paths.review_for("R-1"),
                                                          capture_output=True, text=True).stdout.strip() == "",
        },
    }
    del run
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
