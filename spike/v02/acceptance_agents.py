"""Scripted agents for the fake harness in test_acceptance.py. Like tests/scenarios.py, each decides only from
what the tools return and what is in its worktree.

A requirement's text may carry `[files: a.py, b.py]`: the plan is one part per file, each after the one
before. Without it the plan owns core.py and app.py. The planner's intake splits words that contain 新需求
into a new requirement; any other words become one defect on the plan's last file, citing the person's words.
FH_ACC_REVIEW_DEFECT=1: the first review of the whole files a defect (a rework round before the first report).
"""

from __future__ import annotations

import os
import re

DEFAULT_FILES = ["core.py", "app.py"]


def files_of(text: str) -> list[str]:
    m = re.search(r"\[files:\s*([^\]]+)\]", text)
    return [f.strip() for f in m.group(1).split(",")] if m else list(DEFAULT_FILES)


def planner(agent) -> str:
    if agent.purpose == "plan":
        req = agent.call("get_requirement")
        files = files_of(req["requirement"]["text"]) if "follows" not in req else ["weekly.py"]
        parts = []
        for i, f in enumerate(files):
            parts.append({"name": f"p{i}", "title": f"部分 {f}", "spec": f"Write {f}.", "files": [f],
                          "checks": [f"{f} exists.", f"{f} says done."],
                          "depends_on": [f"p{i - 1}"] if i else [], "review_first": False})
        agent.call("create_plan", summary="一步一步写好，整体检查一遍再交给你。", tasks=parts)
        return str(len(parts))
    if agent.purpose == "intake":
        req = agent.call("get_requirement")
        view = agent.call("get_task")
        words = req["person_feedback"]["text"]
        if "新需求" in words:
            agent.call("split_feedback", reason="the words ask for a feature the requirement did not mention")
            return "split"
        files = view["task"]["files"]
        last = next((f for f in files if os.path.basename(f).startswith("app")), files[-1])
        agent.call("file_feedback", defects=[{"check_id": "person", "file": last, "quote": words[:8],
                                              "summary": f"{last}: what the person describes still happens"}])
        return "filed"
    if agent.purpose == "report":
        agent.call("get_task")
        agent.call("write_report", text="交付了，打开就能用。")
        return "reported"
    from tests import scenarios  # rulings as in v0.1
    return scenarios.ruling(agent)


def implementer(agent) -> str:
    view = agent.call("get_task")
    task = view["task"]
    for d in view["defects"]:
        if d["status"] == "open":
            agent.write(d["file"], agent.read(d["file"]) + f"# fixed {d['id']}\n")
            agent.call("mark_fixed", defect_id=d["id"], note="fixed")
    if "parts" not in view:  # a part writes its own files; the integration only fixes
        for name in task["files"]:
            agent.write(name, f"# {task['id']} done\n")
    agent.call("submit_change", summary="done")
    return "submitted"


def reviewer(agent) -> str:
    view = agent.call("get_task")
    for d in view["defects"]:
        if d["status"] == "fixed":
            agent.call("verify_fix", defect_id=d["id"], passed=f"# fixed {d['id']}" in agent.read(d["file"]),
                       note="checked")
    if os.environ.get("FH_ACC_REVIEW_DEFECT") and "parts" in view and view["task"]["round"] == 0:
        check = view["acceptance_checks"][-1]["id"]
        agent.call("report_defect", check_id=check, file=view["task"]["files"][-1], summary="misses a line")
        agent.call("finish_review", verdict="request_changes")
        return "changes requested"
    agent.call("finish_review", verdict="approve")
    return "approved"
