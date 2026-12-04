"""Scripted agents for the fake harness. Each function is one kind of session; it decides only from
what the tools return and what is in its worktree, exactly as a fresh model session would.

Knobs come from environment variables the test sets, so one module serves every scenario:

    FH_REVIEW_MODE   strict (default) | picky (files a new defect every round) | approve
    FH_IMPL_MODE     honest (default) | dispute (leaves a note against every defect) | lazy (does nothing)
    FH_PLAN_MODE     task (default) | ask (asks the person first, in the conversation) | lazy (does nothing)
    FH_RULING_MODE   dismiss (default) | uphold | extend | escalate (asks the person, then carries their answer out)
"""

from __future__ import annotations

import os

BUGGY = "def paginate(items, page, size):\n    return items[(page - 1) * size:page * size]\n"
GOOD = ("def paginate(items, page, size):\n"
        "    if page < 1 or size < 1:\n"
        "        raise ValueError('page and size must be >= 1')\n"
        "    return items[(page - 1) * size:page * size]\n")
TESTS = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
REQUIREMENT = "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。"
QUESTION = "非法参数时抛 ValueError 还是 TypeError？"


def mode(name: str, default: str) -> str:
    return os.environ.get(name, default)


def planner(agent) -> str:
    if agent.purpose == "plan":
        return plan(agent)
    if agent.purpose == "ruling":
        return ruling(agent)
    return report(agent)


def plan(agent) -> str:
    req = agent.call("get_requirement")
    m = mode("FH_PLAN_MODE", "task")
    if m == "lazy":
        return "I could not decide."
    # Design 5.13: before the plan the planner talks with the person, a turn at a time. (In `converse` sessions the
    # fake settles for this planner; what it asks, it asks from the plan session, which may also reply.)
    said = [t["text"] for t in req["conversation"]["turns"] if t["who"] == "person" and t["kind"] == "say"]
    if m == "ask" and not said and not req["conversation"]["person_said_start"]:
        agent.call("reply", kind="ask", text=QUESTION)
        return "asked"
    checks = ["按页码取出这一页的内容，页码从 1 开始，每页条数由调用方给定。",
              "页码或每页条数小于 1 时抛出 ValueError，而不是返回空列表。"]
    if req["plans"]:  # the person did not agree with an earlier plan: answer what they said
        checks.append("Revised after: " + said[-1])
    result = agent.call("create_task", title="分页函数 paginate", spec="Write paginate() in pager.py with tests.",
                        files=["pager.py", "test_pager.py"], checks=checks,
                        summary="我会在 pager.py 里写一个分页函数：给它一个列表、页码和每页条数，它返回这一页的内容，"
                                "页码从 1 开始。页码或每页条数不合法时直接报错，不会悄悄返回空结果。"
                                "另外会附上单元测试。我没有加你没提到的功能，比如总页数计算。")
    return result["task_id"]


def ruling(agent) -> str:
    """The planner rules on the notes left on a task (design 5.12). A note against a defect: let through (the
    defect is closed) unless FH_RULING_MODE is uphold. The round limit: dismiss what is open (mode dismiss), then
    more rounds. Mode escalate, or a note the store says the person must hear of: ask, and carry the answer out
    in the session that follows it."""
    req = agent.call("get_requirement")
    task = agent.call("get_task")
    quote = req["requirement"]["text"][:12]
    m = mode("FH_RULING_MODE", "dismiss")
    notes = [n for n in task.get("notes", []) if n["status"] == "open" and n["kind"] != "info"]
    answer = next((n["person_asked"] for n in notes if (n.get("person_asked") or {}).get("answered")), None)
    if not answer and (m == "escalate" or any(n.get("must_ask_the_person_first") for n in notes)):
        agent.call("escalate", question="验收者一直在提新问题，要继续吗？", options=["继续", "按现状交付"])
        return "asked a person"
    if answer and answer["choice"] == "按现状交付":  # the person's word: the planner carries it out
        agent.call("accept_as_is", reason="the person takes it as it is", quote=answer["choice"])
        return "accepted as is"
    for n in notes:
        if n.get("topic") == "rounds":
            if m == "dismiss":
                for d in agent.call("get_task")["defects"]:
                    if d["status"] == "open":
                        agent.call("dismiss_defect", defect_id=d["id"], reason="beyond the requirement", quote=quote)
            agent.call("rule_note", note_id=n["id"], verdict="let_through", reason="the rest can be fixed")
        elif n.get("defect_id"):
            agent.call("rule_note", note_id=n["id"], verdict="refuse" if m == "uphold" else "let_through",
                       reason="ruled", quote=quote)
        else:
            agent.call("rule_note", note_id=n["id"], verdict="let_through", reason="ruled")
    return "ruled"


def report(agent) -> str:
    agent.call("get_task")
    agent.call("write_report", text="交付了 paginate，检查项都已覆盖。")
    return "reported"


def implementer(agent) -> str:
    task = agent.call("get_task")
    m = mode("FH_IMPL_MODE", "honest")
    if m == "lazy":
        return "nothing done"
    if task["latest_change"] is None:
        agent.write("pager.py", BUGGY)  # the first version forgets the error case
        agent.write("test_pager.py", TESTS)
        agent.write("notes.txt", "scratch outside the task\n")
    for d in task["defects"]:
        if d["status"] != "open":
            continue
        if m == "dispute" and not d["dispute_reason"] and not d["ruling_note"]:
            agent.call("leave_note", kind="ruling", text="this is out of scope", defect_id=d["id"])
            continue
        agent.write("pager.py", GOOD + f"# fixed {d['id']}\n")
        agent.call("mark_fixed", defect_id=d["id"], note="added the check")
    result = agent.try_call("submit_change", summary="paginate with validation")
    return str(result)


def reviewer(agent) -> str:
    if agent.purpose == "align":  # a plan's check before work starts (design 5.10): nothing to raise
        agent.call("finish_alignment")
        return "nothing to raise"
    task = agent.call("get_task")
    m = mode("FH_REVIEW_MODE", "strict")
    code = agent.read("pager.py") if os.path.exists(os.path.join(agent.cwd, "pager.py")) else ""
    for d in task["defects"]:
        if d["status"] == "fixed":
            agent.call("verify_fix", defect_id=d["id"], passed="raise ValueError" in code, note="checked")
    error_check = next(c["id"] for c in task["acceptance_checks"] if "ValueError" in c["text"])
    if m == "approve":
        pass
    elif "raise ValueError" not in code and not any(d["status"] == "open" for d in agent.call("get_task")["defects"]):
        agent.call("report_defect", check_id=error_check, file="pager.py", summary="paginate([1], 0, 1) returns []")
    elif m == "picky":
        agent.call("report_defect", check_id=error_check, file="pager.py",
                   summary=f"another edge case, round {task['task']['round']}")
    open_now = [d for d in agent.call("get_task")["defects"] if d["status"] == "open"]
    agent.try_call("finish_review", verdict="request_changes" if open_now else "approve")
    return "reviewed"


def researcher(agent) -> str:
    """Research before the plan (design 5.11): finds nothing, and says so."""
    agent.call("get_requirement")
    agent.call("finish_research", note="没找到合适的。")
    return "nothing"


def sleepy_implementer(agent) -> str:
    """For crash tests (tests/test_recovery.py). With FH_IMPL_SLEEP=<seconds> set, the session reads its
    task, writes its own pid to the file FH_SLEEP_MARKER names, and then sleeps, so a test can leave the
    harness running after the scheduler dies. If it wakes up, it tries to write (a revoked token must be
    refused). Without FH_IMPL_SLEEP it is the honest implementer."""
    import time

    seconds = os.environ.get("FH_IMPL_SLEEP")
    if not seconds:
        return implementer(agent)
    agent.call("get_task")
    marker = os.environ.get("FH_SLEEP_MARKER")
    if marker:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    time.sleep(float(seconds))
    return str(agent.try_call("submit_change", summary="woke up late"))
