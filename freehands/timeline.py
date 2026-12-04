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

from .store import AWAITING, FREE_ANSWER, TALKING, TERMINAL_REQUIREMENT, Store

QUIET = {"get_task", "get_requirement", "set_session_process", "revoke_sessions", "begin_session", "escalate"}
ROLE_OF = {"human": "human", "planner": "planner", "implementer": "implementer", "reviewer": "reviewer",
           "researcher": "researcher", "system": "system"}
PURPOSE = {"converse": "和人对话", "plan": "拆计划", "ruling": "裁定", "report": "写交付报告", "implement": "实现", "review": "验收",
           "intake": "看打回的意见", "resolve": "解决合并冲突", "align": "开工前核对计划", "settle": "处理核对意见",
           "research": "找可以借鉴的现成项目", "scan": "写计划前扫描代码"}
BORROW_WORDS = {"code": "拷代码", "library": "用作依赖", "structure": "参考结构", "edge_cases": "参考边界情况"}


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
                revised = len(store.spec_revisions(tid_))
                spec = task["spec"] + (f"\n\n（这是开工前核对后改过 {revised} 处的版本，改了哪里见下面的修改记录。）"
                                       if revised else "")
                items.append({**base, "id": f"{base['id']}-{tid_}", "kind": "plan", "task": task["id"],
                              "title": task["title"], "spec": spec, "files": json.loads(task["files"]),
                              "task_status": task["status"], "checks": store.checks(task["id"], active_only=False)})
        elif a == "approve_plan":
            items.append({**base, "kind": "approval", "drop": args.get("drop") or [], "edit": args.get("edit") or {},
                          "add": (args.get("add") or []) + [t for ts in (args.get("add_to") or {}).values() for t in ts]})
        elif a == "replan":  # a store older than the conversation: the person sent a plan back with a reason
            items.append({**base, "kind": "replan", "text": args.get("note", ""), "voided": result.get("voided", [])})
        elif a == "say":  # design 5.13: the conversation before the plan, every turn as it was said
            voided = result.get("voided") or []
            items.append({**base, "kind": "say", "verb": "在对话里说" + (f"（不同意计划，{', '.join(voided)} 作废）"
                                                                    if voided else "")
                          + ("（扫描还在进行：扫描先做完，规划者之后读这句话）" if result.get("scanning") else ""),
                          "text": args.get("text", "")})
        elif a == "start":
            items.append({**base, "kind": "say", "verb": "说「开始」：别再问了，用现有的信息写计划", "text": ""})
        elif a == "reply":
            if args.get("kind") == "ask":
                items.append({**base, "kind": "say", "verb": "问人", "text": args.get("text", "")})
            else:
                kept = "（沿用已有的扫描报告，不再扫描）" if result.get("scan") == "kept" else ""
                items.append({**base, "kind": "say", "verb": "认为方向定了，写下它对需求的理解" + kept,
                              "text": args.get("reading", "")})
        elif a == "begin_scan":  # design 5.14: the scan of the code, between "settled" and the plan
            items.append({**base, "kind": "system",
                          "text": f"方向定了，写计划之前请验收者先扫描代码；系统交给验收者的是存储里的对话（{len(result.get('turns') or [])} 轮，"
                                  "逐字）和规划者的理解，规划者改不了这两样"})
        elif a == "report_scan":
            parts = [("人要了什么", args.get("asked", "")), ("相关的代码在哪", args.get("code", "")),
                     ("代码里还要人定的事", args.get("decide", "") or "没有"),
                     ("规划者的理解和人的话不一致的地方", args.get("departs", "") or "没有")]
            items.append({**base, "kind": "say", "verb": "扫描了代码，交回报告",
                          "text": "\n\n".join(f"【{title}】\n{text}" for title, text in parts)})
        elif a == "skip_scan":
            items.append({**base, "kind": "system", "text": "仓库里还没有任何文件，没有代码可看：这次扫描记为跳过，规划者直接写计划"})
        elif a == "end_scan":
            items.append({**base, "kind": "system",
                          "text": "扫描代码没有交回报告，规划者在没有报告的情况下写计划；计划给人看时会说明这一点。"
                                  + (f"原因：{args.get('note', '')}" if args.get("note") else "")})
        elif a == "answer_decision":
            items.append({**base, "kind": "answer", "decision": args.get("decision_id"), "choice": result.get("choice"),
                          "text": args.get("note", ""), "check": args.get("new_check", ""),
                          "check_id": result.get("new_check")})
        elif a == "start_work":
            items.append({**base, "kind": "system", "text": f"{base['task']} 开工"})
        elif a == "record_change":
            ignored, unplanned = args.get("ignored") or [], result.get("unplanned") or []
            done = "，写好了（和其他部分一起检查）" if result.get("status") == "developed" else "，送去验收"
            items.append({**base, "kind": "system", "text": f"提交 {args.get('sha', '')[:10]}{done}"
                          + (f"；计划里没提到、这次也改了：{', '.join(unplanned)}" if unplanned else "")
                          + (f"；没有提交（缓存、日志或过大的新文件）：{', '.join(ignored)}" if ignored else "")})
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
        elif a == "leave_note":  # v0.12 (design 5.12): a note for the planner, in its author's own words
            kind = {"info": "告知", "ruling": "请规划者裁决", "person": "认为要问人"}.get(args.get("kind"), "")
            about = f"（针对 {args.get('defect_id')}）" if args.get("defect_id") else ""
            items.append({**base, "kind": "say", "verb": f"给规划者留言 {result.get('note_id', '')}：{kind}{about}",
                          "text": args.get("text", ""), "ref": args.get("defect_id") or None,
                          **({"tone": "dispute"} if args.get("defect_id") else {})})
        elif a == "rule_note":
            verdict = {"let_through": "放行", "refuse": "拒绝"}.get(args.get("verdict"), args.get("verdict"))
            onward = f"，任务接着走（{result['task_status']}）" if result.get("task_status") else ""
            items.append({**base, "kind": "say", "verb": f"{verdict}留言 {args.get('note_id')}{onward}",
                          "text": args.get("reason", "") + (f"（引用：「{args.get('quote')}」）" if args.get("quote") else "")})
        elif a in ("system_note", "hold_for_notes"):
            items.append({**base, "kind": "system", "text": (f"{base['task']} 停下，等规划者裁决留言" if a == "hold_for_notes"
                                                             else f"系统给规划者留言：{args.get('text', '')}")})
        elif a == "set_check":
            op = {"add": "加检查项", "change": "改检查项", "move": "挪检查项", "drop": "删检查项",
                  "replace": "用人后来的话替换检查项"}.get(args.get("op"), "改检查项")
            items.append({**base, "kind": "say", "verb": f"{op} {args.get('check_id') or result.get('check_id') or ''}",
                          "text": "；".join(x for x in (args.get("text", ""), f"理由：{args.get('reason', '')}",
                                                       f"引用：「{args['quote']}」" if args.get("quote") else "") if x)})
        elif a == "amend_plan":
            what = [f"加部分 {', '.join(result['added'].values())}" if result.get("added") else "",
                    f"作废 {', '.join(result['voided'])}" if result.get("voided") else "",
                    f"改依赖 {', '.join(result['depends'])}" if result.get("depends") else ""]
            items.append({**base, "kind": "say", "verb": "改计划：" + "；".join(w for w in what if w),
                          "text": args.get("reason", "")})
        elif a == "accept_as_is":
            items.append({**base, "kind": "say", "verb": "按人的话，按现状通过",
                          "text": f"{args.get('reason', '')}（引用：「{args.get('quote', '')}」）"})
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
        elif a == "accept_delivery":
            items.append({**base, "kind": "accept", "text": args.get("note", "")})
        elif a == "send_back":
            items.append({**base, "kind": "rework", "text": args.get("text", "")})
        elif a == "reply_delivery":
            items.append({**base, "kind": "reply", "text": args.get("text", "")})
        elif a == "accept_for_person":
            items.append({**base, "kind": "say", "verb": "把你的回复当作验收通过", "text": args.get("quote", "")})
        elif a == "file_feedback":
            for i, d in enumerate(args.get("defects") or []):
                items.append({**base, "id": f"{base['id']}-{i}", "kind": "defect", "check": d.get("check_id"),
                              "check_text": "", "file": d.get("file"), "text": d.get("summary", ""),
                              "quote": d.get("quote", "")})
        elif a == "void_check":
            items.append({**base, "kind": "say", "verb": f"作废检查项 {args.get('check_id')}", "text": args.get("quote", "")})
        elif a == "record_conflict":
            files = ", ".join(args.get("files") or [])
            if "conflict_with" in result:  # two parts of the plan, built at once, changed the same lines (v0.12)
                others = "、".join(result.get("conflict_with") or [])
                text = (f"{base['task']} 合进需求分支时有冲突：{files}" + (f"（和 {others} 改了同一处）" if others else "")
                        + "，交给实现者处理，处理完再合进来")
            else:
                text = f"把主分支合进来时有冲突：{files}，交给实现者处理，处理完再验收"
            items.append({**base, "kind": "system", "text": text})
        elif a == "begin_alignment":
            items.append({**base, "kind": "system", "text": "开工前先核对计划"})
        elif a == "flag_issue":
            items.append({**base, "kind": "say", "verb": f"对 {args.get('part')} 提出{'冲突' if args.get('kind') == 'conflict' else '歧义'}",
                          "text": args.get("text", "") + (f"（原文：「{args.get('quote')}」）" if args.get("quote") else "")})
        elif a == "revise_spec":
            items.append({**base, "kind": "say", "verb": f"修改 {args.get('part')} 的任务说明",
                          "text": f"「{args.get('old', '')}」→「{args.get('new', '')}」"})
        elif a == "answer_flag":
            items.append({**base, "kind": "say", "verb": f"{'采纳' if args.get('adopt') else '不采纳'} {args.get('flag_id')}",
                          "text": args.get("note", "")})
        elif a == "end_alignment":
            items.append({**base, "kind": "system", "text": "核对计划没有正常结束，按原来的任务说明开工"})
        elif a == "request_research":  # design 5.11
            items.append({**base, "kind": "say", "verb": "问完问题，请调研者先找有没有现成的可以借鉴",
                          "text": args.get("focus", "")})
        elif a == "add_reference":
            stars = f"，{args['stars']} 星" if isinstance(args.get("stars"), int) else ""
            items.append({**base, "kind": "say",
                          "verb": f"找到参考：{args.get('name', '')}（{BORROW_WORDS.get(args.get('borrow'), '')}）",
                          "text": f"{args.get('what', '')}\n{args.get('detail', '')}\n{args.get('url', '')}"
                                  f"（{args.get('license', '')}，最近更新 {args.get('last_activity', '')}{stars}）"})
        elif a == "finish_research":
            items.append({**base, "kind": "say", "verb": f"调研结束，找到 {result.get('references', 0)} 条参考",
                          "text": args.get("note", "")})
        elif a == "end_research":
            items.append({**base, "kind": "system", "text": "调研没有正常结束，规划者用已经找到的参考（或者从零）写计划"})
        elif a == "record_main_merged" and result.get("change_id"):
            items.append({**base, "kind": "system", "text": "主分支已合进需求分支"})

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


def composer(store: Store, rid: str | None, running: bool) -> dict:
    """What the person can do now, and what their words will be stored as."""
    if rid is None:
        return {"mode": "new"}
    req = store.requirement(rid)
    decision = store.open_decision(rid) or next(iter(store.open_account_decisions(rid)), None)
    if decision:
        # `free`: the person may write their own answer instead of an option (only where the work can simply
        # go on; the system's questions with fixed effects need one of their options).
        effects = json.loads(decision["effects"]) if decision.get("effects") else []
        return {"mode": "answer", "decision": decision["id"], "question": decision["question"],
                "options": decision["options"], "can_add_check": bool(decision["task_id"]),
                "free": "resume" in effects}
    if req["status"] == TALKING:  # design 5.13: the planner asked; the person answers in their own words
        return {"mode": "talk", "can_start": not req["start_now"]}
    if req["status"] == "awaiting_approval":
        task = store.current_task(rid)
        return {"mode": "approve", "task": task["id"] if task else None}
    if req["status"] == AWAITING:  # delivered: the person accepts it, or says what is wrong (design 5.9)
        return {"mode": "accept", "reports": len(store.reports(rid))}
    if req["status"] in TERMINAL_REQUIREMENT:
        return {"mode": "done", "status": req["status"]}
    # Before the plan the person may say "start" at any time, also while the planner is still thinking.
    can_start = req["status"] == "draft" and not req["start_now"] and not req["settled"]
    return {"mode": "working" if running else "idle", "can_start": can_start}


def summary(store: Store) -> list[dict]:
    """The requirement list, newest first, with what each one waits on."""
    out = []
    for req in reversed(store.requirements()):
        task = store.current_task(req["id"])
        waiting = bool(store.open_decision(req["id"]) or store.open_account_decisions(req["id"])) \
            or req["status"] in (TALKING, "awaiting_approval", AWAITING)

        def status(t: dict) -> str:
            """A task that waits for the planner's ruling (`noted`, design 5.12), in the words the page knows:
            waiting for the person if the planner asked them, else being checked."""
            if t["status"] != "noted":
                return t["status"]
            return "escalated" if store._open_on(req["id"], t["id"]) else "in_review"
        shown = task and {"id": task["id"], "status": status(task), "round": task["round"],
                          "round_limit": task["round_limit"]}
        parts = [t for t in store._active_tasks(req["id"]) if t["kind"] == "dev"]
        if parts:  # a plan: the integration once it exists; before, the parts together (design 6.1)
            integ = next((t for t in store._active_tasks(req["id"]) if t["kind"] == "integration"), None)
            if integ:
                shown = {"id": integ["id"], "status": status(integ), "round": integ["round"],
                         "round_limit": integ["round_limit"]}
            else:
                started = any(t["status"] != "todo" for t in parts)
                shown = {"id": None, "status": "escalated" if any(status(t) == "escalated" for t in parts)
                         else "in_progress" if started else "todo",
                         "round": max(t["round"] for t in parts), "round_limit": None,
                         "parts": len(parts), "parts_done": sum(t["status"] == "merged" for t in parts)}
        if shown and store.open_feedback(req["id"]) and shown.get("status") == "merged":
            shown = {**shown, "status": "intake"}  # sent back: the planner reads the person's words (design 5.9)
        out.append({"id": req["id"], "text": req["text"], "status": req["status"], "waiting": waiting,
                    "task": shown})
    return out


# --- the conversation: only the person and FreeHands ---------------------------------------------
#
# The person talks to FreeHands, not to the agents behind it. So the conversation has two voices:
# the person's words, verbatim, and FreeHands. And FreeHands speaks only when the person has to read
# or do something (2026-11-29): its turns in the conversation before the plan (v0.12, stage 3: the planner's
# questions are FreeHands speaking), the plan summary they approve, a question, a problem that holds the
# work up, and the delivery report. It is one conversation: what the planner asks before the plan (`ask`) and
# what is asked while the work goes on (`decision`) are both FreeHands asking, and what the person says back
# (`say`, `answer`) are both their words, stored as typed. How the work goes in between (parts starting, reviews, rework
# rounds, rulings, merges) is the work log's (`timeline`), not here; a live line names only the stage.

DOING = {"converse": "读你说的话", "plan": "拆计划", "ruling": "检查代码", "report": "写交付说明", "implement": "写代码", "review": "检查代码",
         "intake": "看你说的问题", "resolve": "合并别的改动", "align": "核对计划", "settle": "核对计划",
         "research": "找有没有现成的可以借鉴", "scan": "看现有的代码"}
# Design 5.14: said to the person above a plan that was made without the scan of the code, so they read it at the
# moment they decide whether to approve. The system's words, not the planner's.
# Design 5.14 (the person's decision, 2026-12-03): the person spoke while the code was being read. Nothing stops;
# the stage line tells them their words arrived and that the answer comes after the reading. It follows "正在".
SCAN_HEARD = "看现有的代码（你刚说的话收到了，看完就回你）"
NOT_SCANNED = "**提醒：**写这份计划之前，我没能先看一遍现有的代码（试了两次都没有完成）。计划是只凭你说的话写的，和现有代码对不上的地方，要到动手时才会发现。"


def conversation(store: Store, rid: str, auto: float | None = None) -> list[dict]:
    """`auto`: when the scheduler starts again by itself (the page's runner), if it will."""
    items: list[dict] = []
    texts: dict[str, str] = {}  # check id -> text

    def check_text(task_id, check_id):
        if check_id not in texts and task_id:
            texts.update({c["id"]: c["text"] for c in store.checks(task_id, active_only=False)})
        if check_id and check_id not in texts:
            row = store._one("SELECT text FROM checks WHERE id = ?", check_id)
            texts[check_id] = row["text"] if row else ""
        return texts.get(check_id, "")

    def say(e, kind, **fields):
        items.append({"id": f"e{e['n']}", "ts": e["ts"], "order": e["ts"], "kind": kind, **fields})

    stamps: list[float] = []  # every event of the requirement, shown or not: where a question goes (below)
    for e in store.events():
        detail = json.loads(e["detail"])
        if detail.get("requirement") != rid or not e["ok"]:
            continue
        stamps.append(e["ts"])
        args, result = detail.get("args") or {}, detail.get("result") or {}
        result = result if isinstance(result, dict) else {}
        tid = detail.get("task")
        a = e["action"]
        if a == "submit_requirement":
            say(e, "requirement", who="human", text=args.get("text", ""))
        elif a == "create_task":  # v0.1: one task, its summary written for the person
            task = store.task(result["task_id"])
            caveat = NOT_SCANNED + "\n\n" if result.get("scan") == "failed" else ""
            say(e, "plan", who="freehands", summary=caveat + (task["summary"] or ""), voided=task["status"] == "void")
        elif a == "create_plan":  # the parts, checks and specs are for the implementers: work log only
            ids = list((result.get("parts") or {}).values())
            voided = bool(ids) and all(store.task(i)["status"] == "void" for i in ids)
            caveat = NOT_SCANNED + "\n\n" if result.get("scan") == "failed" else ""
            say(e, "plan", who="freehands", summary=caveat + args.get("summary", ""), voided=voided)
        elif a == "approve_plan":
            add = (args.get("add") or []) + [t for ts in (args.get("add_to") or {}).values() for t in ts]
            say(e, "approval", who="human", add=add, drop=[check_text(tid or _task_of_check(store, c), c)
                                                           for c in (args.get("drop") or [])],
                edit=list((args.get("edit") or {}).values()))
        elif a == "replan":  # a store older than the conversation
            say(e, "replan", who="human", text=args.get("note", ""))
        elif a == "say":  # the person's turn, as typed; `objects`: said instead of approving the plan shown
            say(e, "say", who="human", text=args.get("text", ""), objects=bool(result.get("voided")))
        elif a == "start":
            say(e, "start", who="human", text="")
        elif a == "reply" and args.get("kind") == "ask":  # the planner's turn is FreeHands speaking
            say(e, "ask", who="freehands", text=args.get("text", ""), turn=result.get("turn"))
        elif a == "answer_decision":  # a person's own words instead of an option: no choice to show
            choice = result.get("choice")
            say(e, "answer", who="human", choice=None if choice == FREE_ANSWER else choice, text=args.get("note", ""),
                check=args.get("new_check", ""))
        elif a == "write_report":
            say(e, "report", who="freehands", text=args.get("text", ""))
        elif a == "accept_delivery" and e["role"] == "human":
            say(e, "accept", who="human", text=args.get("note", ""))
        elif a == "accept_delivery":  # the configured auto-accept: something the person should know of
            say(e, "notice", who="freehands", text="一直没有等到你的验收，按设置自动算作验收通过了。")
        elif a == "send_back":
            say(e, "rework", who="human", text=args.get("text", ""))
        elif a == "reply_delivery":
            say(e, "reply", who="human", text=args.get("text", ""))
        elif a == "accept_for_person":  # the planner read the reply as acceptance: the person should know
            say(e, "notice", who="freehands", text="收到，这次交付验收通过，这条需求结束了。")

    # An account's usage limit holds the work up: a problem the person should know of, though nothing to
    # decide, so a line in plain words, no harness named (design 8.6). "It goes on by itself" only when it will.
    for s in store.sessions(rid):
        if s["limited"] == "timed" and s["ended"]:
            until = s["limited_until"]
            text = f"{DOING.get(s['purpose'], '工作')}用的额度用完了" + (
                f"，预计 {time.strftime('%H:%M', time.localtime(until))} 恢复" if until else "")
            if auto and until and until > time.time():  # the runner restarts at each pause's end in turn
                text += "，到时会自动继续"
            items.append({"id": f"q{s['n']}", "ts": s["ended"], "order": s["ended"], "kind": "notice",
                          "who": "freehands", "text": text + "。"})

    # A question is stored a moment before the log entry of the action that raised it. It goes right after that
    # entry: the first event at or after the moment it was raised, counting the events not shown here too (the
    # agent's `escalate` is not shown), or it would land after the person's answer to it.
    logged = sorted(stamps + [i["ts"] for i in items])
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
    # In a plan, a question on one part stops only that part: the others' work goes on.
    asked = store._open_on(rid, None) if planned else store.open_decision(rid)
    status = store.requirement(rid)["status"]
    their_turn = asked or store.open_account_decisions(rid) or status in (TALKING, "awaiting_approval", AWAITING)
    asks = [i for i in items if i["kind"] == "ask"]
    for i in asks:  # the one the person is to answer now, if any
        i["status"] = "open" if status == TALKING and i is asks[-1] else "answered"
    if running and not their_turn:
        # The stage only: which parts, which round, who disputes what stay in the work log.
        heard = (store.scanning(rid) or {}).get("said_since")
        stages = list(dict.fromkeys(SCAN_HEARD if x["purpose"] == "scan" and heard else DOING.get(x["purpose"], "工作")
                                    for x in running))
        first = min(x["started"] for x in running)
        items.append({"id": f"live{running[-1]['n']}", "ts": first, "order": first, "kind": "working",
                      "who": "freehands", "doing": "和".join(stages), "started": first})
    return items


def _task_of_check(store: Store, check_id: str) -> str | None:
    row = store._one("SELECT task_id FROM checks WHERE id = ?", check_id)
    return row["task_id"] if row else None
