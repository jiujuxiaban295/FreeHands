"""E2's scripted agents for the fake harness (freehands/adapters/fake.py). No model, no tokens.

The repository has registry.py with `LANGS = ["en"]` and a test that lists the languages. The plan has two parts
built at once: French and German. Each writes its own module and adds its language to the same line of registry.py,
so the second merge into the requirement branch conflicts.

E2_RESOLVE picks what the resolver does:
  clean   resolves registry.py, keeping both languages, and submits
  extra   the same, and also updates tests/test_registry.py (not conflicted), with an `info` note saying so
  giveup  first session: leaves a `ruling` note ("cannot tell which list wins") and ends; after the planner
          rules, resolves as `clean`
E2_EVIDENCE: a file each session appends what it saw to (one JSON line).
"""

from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# The fake harness (run as a script, so it is __main__) imports this module before it starts the MCP server:
# point it at e2_server.py, the unchanged server with E2Store.
_main = sys.modules.get("__main__")
if _main is not None and hasattr(_main, "server_spec"):
    _main.server_spec = lambda: (sys.executable, [os.path.join(HERE, "e2_server.py")])

from tests import scenarios  # noqa: E402

PARTS = [
    {"name": "fr", "title": "加上法语", "spec": "Add fr.py with GREETING = 'bonjour', and add \"fr\" to LANGS in "
     "registry.py.", "files": ["fr.py"], "checks": ["fr.py exists and greets in French.", "LANGS includes fr."],
     "depends_on": [], "review_first": False},
    {"name": "de", "title": "加上德语", "spec": "Add de.py with GREETING = 'hallo', and add \"de\" to LANGS in "
     "registry.py.", "files": ["de.py"], "checks": ["de.py exists and greets in German.", "LANGS includes de."],
     "depends_on": [], "review_first": False},
]


def evidence(agent, what: dict) -> None:
    path = os.environ.get("E2_EVIDENCE")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"role": agent.role, "purpose": agent.purpose, **what}, ensure_ascii=False) + "\n")


def planner(agent) -> str:
    if agent.purpose == "plan":
        agent.call("get_requirement")
        made = agent.call("create_plan", summary="完成后有法语和德语两种问候。", tasks=PARTS)
        return str(len(made["parts"]))
    if agent.purpose == "notes":
        view = agent.call("get_task")
        ruled = []
        for n in view["notes"]:
            if n["status"] == "open":
                agent.call("rule_note", memo_id=n["id"], verdict="refuse",
                           reason="Keep every language both parts add, in plan order (fr, then de); nothing else "
                                  "in registry.py changes.")
                ruled.append(n["id"])
        evidence(agent, {"task": view["task"]["id"], "ruled": ruled, "notes": view["notes"]})
        return "ruled"
    if agent.purpose == "report":
        view = agent.call("get_requirement")
        evidence(agent, {"report_sees_notes": True})
        agent.call("write_report", text="交付了法语和德语两种问候；两部分改了同一行，系统自动解决了冲突。")
        return "reported"
    return scenarios.planner(agent)


def implementer(agent) -> str:
    view = agent.call("get_task")
    task = view["task"]
    if agent.purpose == "resolve":
        return resolve(agent, view)
    lang = "fr" if "法语" in task["title"] else "de"
    agent.write(f"{lang}.py", f"GREETING = {'bonjour' if lang == 'fr' else 'hallo'!r}\n")
    agent.write("registry.py", agent.read("registry.py").replace('LANGS = ["en"]', f'LANGS = ["en", "{lang}"]'))
    agent.call("submit_change", summary=f"added {lang}: its module and its entry in LANGS")
    return "submitted"


def union(block: str) -> list[str]:
    out: list[str] = []
    for item in re.findall(r'"([a-z]{2})"', block):
        if item not in out:
            out.append(item)
    return out


def resolve(agent, view) -> str:
    conflict = view["merge_conflict"]
    evidence(agent, {"task": view["task"]["id"], "merge_conflict": conflict, "notes": view["notes"]})
    mode = os.environ.get("E2_RESOLVE", "clean")
    if mode == "giveup" and not any(n["verdict"] for n in view["notes"]):
        agent.call("leave_note", kind="ruling",
                   text="registry.py: both parts rewrote LANGS; I cannot tell from the specs which order is wanted.")
        return "gave up"
    text = agent.read("registry.py")
    hunk = re.search(r"<<<<<<< .*?\n(.*?)=======\n(.*?)>>>>>>> .*?\n", text, re.S)
    langs = union(hunk.group(1) + hunk.group(2))
    order = ["en", "fr", "de"]
    langs.sort(key=lambda x: order.index(x) if x in order else 99)
    text = text[:hunk.start()] + "LANGS = [" + ", ".join(f'"{x}"' for x in langs) + "]\n" + text[hunk.end():]
    agent.write("registry.py", text)
    if mode == "extra":
        agent.write("tests/test_registry.py", agent.read("tests/test_registry.py").replace(
            'EXPECTED = ["en"]', "EXPECTED = [" + ", ".join(f'"{x}"' for x in langs) + "]"))
        agent.call("leave_note", kind="info", text="Besides registry.py I changed tests/test_registry.py: it lists "
                                                  "every language, and with both parts in it must list fr and de.")
    agent.call("submit_change", summary=f"kept both sides: LANGS = {langs}")
    return "resolved"


def reviewer(agent) -> str:
    view = agent.call("get_task")
    registry = agent.read("registry.py")
    evidence(agent, {"task": view["task"]["id"], "registry": registry,
                     "test": agent.read("tests/test_registry.py"), "parts": [p["title"] for p in view.get("parts", [])]})
    agent.call("finish_review", verdict="approve")
    return "approved"
