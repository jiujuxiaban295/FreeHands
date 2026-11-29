"""The conversation a person sees for one requirement, rebuilt from the store's event log.

Nothing here is a chat transcript kept on the side: every item is an action the store recorded
(refused ones included), or a question raised for a person. So the page always shows exactly
what happened, in the order it happened, and cannot drift from the state.

Each item has `who` (human, planner, implementer, reviewer, system) and `kind`, plus the fields
that kind needs. `composer(store, rid)` says what the person can do next, and so what their
words will be stored as.
"""

from __future__ import annotations

import json
import time

from ..store import TERMINAL_REQUIREMENT, Store

QUIET = {"get_task", "get_requirement", "set_session_process", "revoke_sessions", "begin_session", "escalate"}
ROLE_OF = {"human": "human", "planner": "planner", "implementer": "implementer", "reviewer": "reviewer",
           "system": "system"}
PURPOSE = {"plan": "拆计划", "ruling": "裁定", "report": "写交付报告", "implement": "实现", "review": "验收"}


def _checks(store: Store, task_id: str) -> dict[str, dict]:
    return {c["id"]: c for c in store.checks(task_id, active_only=False)}


def timeline(store: Store, rid: str) -> list[dict]:
    req = store.requirement(rid)
    items: list[dict] = []
    checks_by_task: dict[str, dict] = {}

    def check(task_id, check_id):
        if task_id not in checks_by_task:
            checks_by_task[task_id] = _checks(store, task_id)
        return checks_by_task[task_id].get(check_id)

    sessions = {s["n"]: s for s in store.sessions(rid)}
    for e in store.events():
        detail = json.loads(e["detail"])
        if detail.get("requirement") != rid or e["action"] in QUIET:
            continue
        args, result = detail.get("args") or {}, detail.get("result") or {}
        if not isinstance(result, dict):
            result = {}
        who = ROLE_OF.get(e["role"], "system")
        base = {"id": f"e{e['n']}", "ts": e["ts"], "who": who, "agent": e["actor"], "task": detail.get("task")}
        if not e["ok"]:
            if who == "system" and e["action"] in ("end_session",):
                continue
            items.append({**base, "kind": "refused", "action": e["action"], "reason": detail.get("refused", "")})
            continue
        a = e["action"]
        if a == "submit_requirement":
            items.append({**base, "kind": "requirement", "text": args.get("text", "")})
        elif a == "create_task":
            task = store.task(result["task_id"])
            items.append({**base, "kind": "plan", "task": task["id"], "title": task["title"], "spec": task["spec"],
                          "files": json.loads(task["files"]), "task_status": task["status"],
                          "checks": store.checks(task["id"], active_only=False)})
        elif a == "create_plan":
            for tid_ in (result.get("parts") or {}).values():
                task = store.task(tid_)
                items.append({**base, "id": f"{base['id']}-{tid_}", "kind": "plan", "task": task["id"],
                              "title": task["title"], "spec": task["spec"], "files": json.loads(task["files"]),
                              "task_status": task["status"], "checks": store.checks(task["id"], active_only=False)})
        elif a == "approve_plan":
            items.append({**base, "kind": "approval", "drop": args.get("drop") or [], "edit": args.get("edit") or {},
                          "add": (args.get("add") or []) + [t for ts in (args.get("add_to") or {}).values() for t in ts]})
        elif a == "replan":
            items.append({**base, "kind": "replan", "text": args.get("note", ""), "voided": result.get("voided", [])})
        elif a == "answer_decision":
            items.append({**base, "kind": "answer", "decision": args.get("decision_id"), "choice": result.get("choice"),
                          "text": args.get("note", ""), "check": args.get("new_check", ""),
                          "check_id": result.get("new_check")})
        elif a == "start_work":
            items.append({**base, "kind": "system", "text": f"{base['task']} 开工"})
        elif a == "record_change":
            ignored = args.get("ignored") or []
            done = "，写好了（和其他部分一起检查）" if result.get("status") == "developed" else "，送去验收"
            items.append({**base, "kind": "system", "text": f"提交 {args.get('sha', '')[:10]}{done}"
                          + (f"；任务之外的改动没有提交：{', '.join(ignored)}" if ignored else "")})
        elif a == "create_integration":
            items.append({**base, "kind": "system", "text": f"各部分都已合进需求分支，建 {result.get('task_id')} 整体检查"})
        elif a == "merge":
            kind = (store._one("SELECT kind FROM tasks WHERE id = ?", base["task"]) or {"kind": None})["kind"]
            items.append({**base, "kind": "system", "text": f"{base['task']} 已合进需求分支" if kind == "dev"
                          else f"{base['task']} 已合并到主分支"})
        elif a == "end_session":
            s = sessions.get(_session_n(store, args.get("token")))
            if s:
                items.append({**base, "kind": "session", "agent": s["agent"], "role": s["role"],
                              "purpose": PURPOSE.get(s["purpose"], s["purpose"]), "ok": bool(s["ok"]),
                              "progressed": bool(s["progressed"]), "seconds": s["seconds"] or 0,
                              "tokens_in": s["tokens_in"] or 0, "tokens_cached": s["tokens_cached"] or 0,
                              "tokens_out": s["tokens_out"] or 0, "final_text": s["final_text"] or "",
                              "error": s["error"] or "", "session": s["n"]})
        elif a == "submit_change":
            items.append({**base, "kind": "say", "verb": "声明完成", "text": args.get("summary", "")})
        elif a == "mark_fixed":
            items.append({**base, "kind": "say", "verb": f"修好了 {args.get('defect_id')}", "text": args.get("note", ""),
                          "ref": args.get("defect_id")})
        elif a == "dispute_defect":
            items.append({**base, "kind": "say", "verb": f"对 {args.get('defect_id')} 提出异议",
                          "text": args.get("reason", ""), "ref": args.get("defect_id"), "tone": "dispute"})
        elif a == "report_defect":
            c = check(base["task"], args.get("check_id")) or {}
            items.append({**base, "kind": "defect", "defect": result.get("defect_id"), "check": args.get("check_id"),
                          "check_text": c.get("text", ""), "file": args.get("file"), "text": args.get("summary", "")})
        elif a == "verify_fix":
            items.append({**base, "kind": "verify", "defect": args.get("defect_id"), "passed": bool(args.get("passed")),
                          "text": args.get("note", "")})
        elif a == "finish_review":
            items.append({**base, "kind": "verdict", "verdict": args.get("verdict"),
                          "open": result.get("open_defects", [])})
        elif a == "rule_dispute":
            items.append({**base, "kind": "ruling", "defect": args.get("defect_id"), "verdict": args.get("verdict"),
                          "text": args.get("reason", ""), "quote": args.get("quote", "")})
        elif a == "dismiss_defect":
            items.append({**base, "kind": "ruling", "defect": args.get("defect_id"), "verdict": "dismiss",
                          "text": args.get("reason", ""), "quote": args.get("quote", "")})
        elif a == "extend_rounds":
            items.append({**base, "kind": "say", "verb": "再给两轮", "text": args.get("reason", "")})
        elif a == "write_report":
            items.append({**base, "kind": "report", "text": args.get("text", "")})

    # Questions for a person: the escalate event is skipped above, since the rules also raise
    # questions by themselves (failed fixes, round limit, stalls, git failures).
    roles = {s["agent"]: s["role"] for s in sessions.values()}
    for d in store.decisions(rid):
        who = "system" if d["raised_by"] in ("system", "scheduler") else ROLE_OF.get(roles.get(d["raised_by"]), "system")
        items.append({"id": d["id"], "ts": d["raised_at"], "who": who, "agent": d["raised_by"], "kind": "decision",
                      "task": d["task_id"], "decision": d["id"], "question": d["question"],
                      "options": json.loads(d["options"]), "status": d["status"], "choice": d["choice"],
                      "detail": d["detail"] or ""})
    # A question raised inside an action is stored a moment before that action's log entry (the log is
    # written after the commit), so by time alone it would come ahead of its own cause. Place it right
    # after the first logged event at or after the moment it was raised: the action that raised it.
    logged = sorted((i["ts"] for i in items if i["kind"] != "decision"))
    for i in items:
        if i["kind"] == "decision":
            after = next((t for t in logged if t >= i["ts"]), None)
            i["order"] = (after if after is not None else i["ts"]) + 1e-6
        else:
            i["order"] = i["ts"]
    items.sort(key=lambda i: (i["order"], i["id"]))

    running = [s for s in sessions.values() if s["ended"] is None and s["valid"]]
    if running:
        s = running[-1]
        items.append({"id": f"live{s['n']}", "ts": s["started"], "who": ROLE_OF.get(s["role"], "system"),
                      "agent": s["agent"], "kind": "working", "purpose": PURPOSE.get(s["purpose"], s["purpose"]),
                      "task": s["task_id"], "started": s["started"]})
    return items


def _session_n(store: Store, token) -> int | None:
    if not isinstance(token, str):
        return None
    row = store._one("SELECT n FROM sessions WHERE token = ?", token)
    return row["n"] if row else None


def progress(store: Store, rid: str) -> dict | None:
    """How far a plan of several parts has got, said in plain words and without internal ids.

    Only a plan of `dev` parts has progress: a draft has no tasks, a voided plan has none active,
    and v0.1's single task has no `kind`. The parts keep the order the planner made them in."""
    active = store._active_tasks(rid)
    dev_parts = [t for t in active if t["kind"] == "dev"]
    if not dev_parts:
        return None
    integration = next((t for t in active if t["kind"] == "integration"), None)
    titles = {t["id"]: t["title"] for t in dev_parts}
    return {
        "total": len(dev_parts),
        "done": sum(1 for t in dev_parts if t["status"] == "merged"),
        "parts": [{"title": t["title"], "status": t["status"], "review_first": bool(t["review_first"]),
                   "after": [titles[d] for d in json.loads(t["depends_on"] or "[]") if d in titles],
                   "round": t["round"]} for t in dev_parts],
        "integration": None if integration is None else {
            "title": integration["title"], "status": integration["status"], "round": integration["round"],
            "round_limit": integration["round_limit"]},
    }


def composer(store: Store, rid: str | None, running: bool) -> dict:
    """What the person can do now, and what their words will be stored as."""
    if rid is None:
        return {"mode": "new"}
    req = store.requirement(rid)
    decision = store.open_decision(rid) or next(iter(store.open_account_decisions(rid)), None)
    if decision:
        return {"mode": "answer", "decision": decision["id"], "question": decision["question"],
                "options": decision["options"], "can_add_check": bool(decision["task_id"])}
    if req["status"] == "awaiting_approval":
        task = store.current_task(rid)
        return {"mode": "approve", "task": task["id"] if task else None}
    if req["status"] in TERMINAL_REQUIREMENT:
        return {"mode": "done", "status": req["status"]}
    return {"mode": "working" if running else "idle"}


def summary(store: Store) -> list[dict]:
    """The requirement list, newest first, with what each one waits on."""
    out = []
    for req in reversed(store.requirements()):
        task = store.current_task(req["id"])
        waiting = bool(store.open_decision(req["id"]) or store.open_account_decisions(req["id"])) \
            or req["status"] == "awaiting_approval"
        shown = task and {"id": task["id"], "status": task["status"], "round": task["round"],
                          "round_limit": task["round_limit"]}
        parts = [t for t in store._active_tasks(req["id"]) if t["kind"] == "dev"]
        if parts:  # a plan: the integration once it exists; before, the parts together (design 6.1)
            integ = next((t for t in store._active_tasks(req["id"]) if t["kind"] == "integration"), None)
            if integ:
                shown = {"id": integ["id"], "status": integ["status"], "round": integ["round"],
                         "round_limit": integ["round_limit"]}
            else:
                started = any(t["status"] != "todo" for t in parts)
                shown = {"id": None, "status": "escalated" if any(t["status"] == "escalated" for t in parts)
                         else "in_progress" if started else "todo",
                         "round": max(t["round"] for t in parts), "round_limit": None,
                         "parts": len(parts), "parts_done": sum(t["status"] == "merged" for t in parts)}
        out.append({"id": req["id"], "text": req["text"], "status": req["status"], "waiting": waiting,
                    "task": shown})
    return out


# --- the conversation: only the person and FreeHands ---------------------------------------------
#
# The person talks to FreeHands, not to the agents behind it. So the conversation has two voices:
# the person's words, verbatim, and FreeHands: the planner's plan summary, rulings, questions and
# report, plus progress lines the system writes from the state in plain words. Which harness did
# what, sessions, tokens and refused calls belong to the work log (`timeline`), not here.

DOING = {"plan": "拆计划", "ruling": "裁定分歧", "report": "写交付报告", "implement": "写代码", "review": "检查代码"}


def _quote(text: str) -> str:
    return f"「{text.strip().rstrip('。.；;')}」"


def conversation(store: Store, rid: str, auto: float | None = None) -> list[dict]:
    """`auto`: when the scheduler starts again by itself (the page's runner), if it will."""
    items: list[dict] = []
    texts: dict[str, str] = {}  # check id -> text
    defect_check: dict[str, str] = {}  # defect id -> check id
    changes: dict[str, int] = {}  # task id -> changes sent to review so far

    def check_text(task_id, check_id):
        if check_id not in texts and task_id:
            texts.update({c["id"]: c["text"] for c in store.checks(task_id, active_only=False)})
        if check_id and check_id not in texts:  # the whole's review cites the parts' checks
            row = store._one("SELECT text FROM checks WHERE id = ?", check_id)
            texts[check_id] = row["text"] if row else ""
        return texts.get(check_id, "")

    def title(task_id):
        row = store._one("SELECT title, kind, review_first FROM tasks WHERE id = ?", task_id) if task_id else None
        return dict(row) if row else {"title": "", "kind": None, "review_first": 0}

    def defect_text(task_id, defect_id):
        if defect_id not in defect_check and task_id:
            defect_check.update({d["id"]: d["check_id"] for d in store.defects(task_id)})
        return check_text(task_id, defect_check.get(defect_id))

    def say(e, kind, **fields):
        items.append({"id": f"e{e['n']}", "ts": e["ts"], "order": e["ts"], "kind": kind, **fields})

    for e in store.events():
        detail = json.loads(e["detail"])
        if detail.get("requirement") != rid or not e["ok"]:
            continue
        args, result = detail.get("args") or {}, detail.get("result") or {}
        result = result if isinstance(result, dict) else {}
        tid = detail.get("task")
        a = e["action"]
        if a == "submit_requirement":
            say(e, "requirement", who="human", text=args.get("text", ""))
        elif a == "create_task":
            task = store.task(result["task_id"])
            say(e, "plan", who="freehands", task=task["id"], title=task["title"], summary=task["summary"] or "",
                voided=task["status"] == "void",
                spec=task["spec"], files=json.loads(task["files"]),
                checks=store.checks(task["id"], active_only=False))
        elif a == "create_plan":
            parts = []
            ids = list((result.get("parts") or {}).values())
            for tid_ in ids:
                task = store.task(tid_)
                after = [store.task(d)["title"] for d in json.loads(task["depends_on"] or "[]")]
                parts.append({"task": tid_, "title": task["title"], "after": after,
                              "review_first": bool(task["review_first"]), "spec": task["spec"],
                              "files": json.loads(task["files"]), "checks": store.checks(tid_, active_only=False)})
            voided = bool(ids) and store.task(ids[0])["status"] == "void"
            say(e, "plan", who="freehands", task=ids[-1] if ids else None, summary=args.get("summary", ""),
                voided=voided, parts=parts, checks=[c for p in parts for c in p["checks"]], title="", spec="", files=[])
        elif a == "approve_plan":
            say(e, "approval", who="human", add=args.get("add") or [], drop=args.get("drop") or [],
                edit=args.get("edit") or {}, texts={c: check_text(tid or _task_of_check(store, c), c)
                                                    for c in (args.get("drop") or [])},
                add_to=args.get("add_to") or {})
        elif a == "replan":
            say(e, "replan", who="human", text=args.get("note", ""))
        elif a == "answer_decision":
            say(e, "answer", who="human", choice=result.get("choice"), text=args.get("note", ""),
                check=args.get("new_check", ""))
        elif a == "start_work":
            t = title(tid)
            # By part (design 6.1): named by its title, never by an id.
            say(e, "progress", who="freehands", text=f"「{t['title']}」开始写了。" if t["kind"] == "dev"
                else "计划确认了，开始写代码。")
        elif a == "record_change":
            n = changes.get(tid, 0)
            changes[tid] = n + 1
            t = title(tid)
            if t["kind"] == "dev" and n == 0:
                text = f"「{t['title']}」写好了，先检查一下，再让后面的部分接着做。" if t["review_first"] \
                    else f"「{t['title']}」写好了。"
            elif t["kind"] == "integration":  # its first change is the merged parts, recorded by the system
                text = "改好了，正在重新检查。"
            else:
                text = "第一版写好了，正在检查。" if n == 0 else "改好了，正在重新检查。"
            say(e, "progress", who="freehands", text=text)
        elif a == "create_integration":
            say(e, "progress", who="freehands", text="各部分都写好了，合在一起，开始整体检查。")
        elif a == "finish_review":
            if args.get("verdict") == "approve":
                t = title(tid)
                say(e, "progress", who="freehands", text=f"「{t['title']}」检查通过了，后面的部分可以开始了。"
                    if t["kind"] == "dev" else "检查通过了。")
            else:
                unmet = list(dict.fromkeys(t for t in (defect_text(tid, d) for d in result.get("open_defects", [])) if t))
                say(e, "progress", who="freehands", text=f"检查发现还有 {len(unmet) or '几'} 处没满足要求，正在修改：",
                    points=unmet)
        elif a == "dispute_defect":
            say(e, "progress", who="freehands",
                text=f"写代码的一方认为这一条超出了你的需求：{_quote(defect_text(tid, args.get('defect_id')))}。我来裁定。")
        elif a in ("rule_dispute", "dismiss_defect"):
            keep = args.get("verdict") == "uphold"
            say(e, "ruling", who="freehands", keep=keep, point=defect_text(tid, args.get("defect_id")),
                reason=args.get("reason", ""), quote=args.get("quote", ""))
        elif a == "extend_rounds":
            say(e, "progress", who="freehands", text="修改的轮数到上限了。我判断剩下的问题还能修好，再给两轮。",
                reason=args.get("reason", ""))
        elif a == "merge":
            if title(tid)["kind"] != "dev":  # a part going into the requirement branch is not news to the person
                say(e, "progress", who="freehands", text="代码已经合并到主分支。")
        elif a == "write_report":
            say(e, "report", who="freehands", text=args.get("text", ""))

    # An account's usage limit that comes back by itself: nothing for the person to decide, so a line in
    # plain words, no harness named (design 8.6). "It goes on by itself" only when it really will.
    for s in store.sessions(rid):
        if s["limited"] == "timed" and s["ended"]:
            until = s["limited_until"]
            text = f"{DOING.get(s['purpose'], '工作')}用的额度用完了" + (
                f"，预计 {time.strftime('%H:%M', time.localtime(until))} 恢复" if until else "")
            if auto and until and until > time.time():  # the runner restarts at each pause's end in turn
                text += "，到时会自动继续"
            items.append({"id": f"q{s['n']}", "ts": s["ended"], "order": s["ended"], "kind": "progress",
                          "who": "freehands", "text": text + "。"})

    logged = sorted(i["ts"] for i in items)
    for d in store.decisions(rid):
        after = next((t for t in logged if t >= d["raised_at"]), d["raised_at"])
        items.append({"id": d["id"], "ts": d["raised_at"], "order": after + 1e-6, "kind": "decision",
                      "who": "freehands", "decision": d["id"], "question": d["question"],
                      "options": json.loads(d["options"]), "status": d["status"], "choice": d["choice"],
                      "detail": d["detail"] or ""})
    items.sort(key=lambda i: (i["order"], i["id"]))

    running = [s for s in store.sessions(rid) if s["ended"] is None and s["valid"]]
    # Once it is the person's turn, an agent still wrapping up its own turn is not news to them.
    planned = any(t["kind"] for t in store._active_tasks(rid))
    # In a plan, a question on one part stops only that part: the others' work is still news.
    asked = store._open_on(rid, None) if planned else store.open_decision(rid)
    their_turn = asked or store.open_account_decisions(rid) or store.requirement(rid)["status"] == "awaiting_approval"
    if running and not their_turn:
        s = running[-1]
        doing = DOING.get(s["purpose"], "工作")
        parts = [store.task(x["task_id"])["title"] for x in running if x["task_id"] and x["purpose"] == "implement"
                 and store.task(x["task_id"])["kind"] == "dev"]
        if len(parts) > 1:  # several parts at once (design 6.1): said by part, by title
            doing = f"同时写 {len(parts)} 部分：" + "、".join(f"「{t}」" for t in parts)
        elif len(running) > 1:
            doing = "同时做 " + "、".join(dict.fromkeys(DOING.get(x["purpose"], "工作") for x in running))
        first = min(x["started"] for x in running)
        items.append({"id": f"live{s['n']}", "ts": first, "order": first, "kind": "working",
                      "who": "freehands", "doing": doing, "started": first})
    return items


def _task_of_check(store: Store, check_id: str) -> str | None:
    row = store._one("SELECT task_id FROM checks WHERE id = ?", check_id)
    return row["task_id"] if row else None
