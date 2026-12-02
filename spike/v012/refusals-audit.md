# FreeHands 存储里全部拒绝动作的地方（提交 2aeba41，freehands/store.py）

我在 2026-12-02 逐处读过并分了类。行号对应 `freehands/store.py`。第 2 行是文档字符串，不是拒绝。

| 类别 | 含义 | 数量 |
|---|---|---|
| 格式 | 参数缺失、写错、编号不存在、重复。agent 改对了再调一次就行 | 66 |
| 顺序 | 这一步现在还不能做，或者已经做过。agent 结束会话，调度器会安排下一步 | 66 |
| 权限 | 谁有权做、人的原话不可改、引用必须照抄 | 12 |
| 冻结 | 计划定下之后不能变，或者一个写死的上限 | 20 |

| 序号 | 行 | 所在函数 | 类别 | 拒绝时说的话 |
|---|---|---|---|---|
| 1 | 361 | `visit` | 格式 | f"`{name}` must be {_describe(hints[name])}, got {type(value).__name__}" |
| 3 | 423 | `act_session` | 格式 | "unknown session token" |
| 4 | 427 | `act_session` | 权限 | "the requirement and task are fixed by your session; do not pass them" |
| 5 | 433 | `_run` | 权限 | f"role `{ctx.role}` may not {action}" |
| 6 | 440 | `_run` | 顺序 | "this session has ended and its token was revoked; a newer session owns this " "work. Stop now." |
| 7 | 450 | `_run` | 格式 | f"bad arguments for {action}: {bad}") from None |
| 8 | 500 | `_requirement` | 格式 | f"no requirement {requirement_id}" |
| 9 | 505 | `_task` | 格式 | "this action needs a task, and none is bound to this session" |
| 10 | 508 | `_task` | 格式 | f"no task {task_id}" |
| 11 | 513 | `_require` | 顺序 | f"task {task['id']} is `{task['status']}`; this needs it to be " f"{' or '.join(f'`{s}`' for s in statuses)}" |
| 12 | 524 | `_defect` | 格式 | f"no defect {defect_id} on {task_id}" |
| 13 | 600 | `_check_quote` | 权限 | f"quote at least {MIN_QUOTE} characters, copied exactly from the requirement or " "from what a person wrote" |
| 14 | 603 | `_check_quote` | 权限 | "the quote is not copied exactly from the requirement or from anything a person " "wrote (notes, answers, checks of source `human`). Copy the words, do not paraphrase." |
| 15 | 613 | `_clean_files` | 格式 | f"`{raw}` is not a path inside the repository" |
| 16 | 617 | `_clean_files` | 格式 | f"`{raw}` is not a path inside the repository: it names the whole repository; " "list the files or directories the task owns" |
| 17 | 621 | `_clean_files` | 格式 | "a file is listed twice" |
| 18 | 644 | `_quote_of_feedback` | 权限 | f"quote the person's words of this send-back, copied exactly (at least {MIN_QUOTE} " "characters); do not paraphrase" |
| 19 | 654 | `_intake` | 顺序 | "no words from the person wait to be taken in" if fb is None else "the person is being asked whether this is a new requirement; end your session" |
| 20 | 657 | `_intake` | 顺序 | "a send-back is taken in on the task that reviews the whole" |
| 21 | 659 | `_intake` | 顺序 | f"task {task['id']} is `{task['status']}`" |
| 22 | 667 | `_submit_requirement` | 格式 | "a requirement needs some text" |
| 23 | 680 | `_approve_plan` | 顺序 | f"requirement {rid} is `{req['status']}`; only a plan awaiting approval can be approved" |
| 24 | 687 | `own_check` | 格式 | f"{check_id} is not an active check of this plan" |
| 25 | 696 | `own_check` | 格式 | "an edited check needs text; drop it instead" |
| 26 | 706 | `own_check` | 格式 | "an added check needs text" |
| 27 | 709 | `own_check` | 格式 | f"{target} is not a part of this plan" |
| 28 | 715 | `own_check` | 格式 | f"{target} is not a part of this plan" |
| 29 | 718 | `own_check` | 格式 | "an added check needs text" |
| 30 | 726 | `own_check` | 冻结 | f"task {t['id']} would be left with {n} acceptance check(s); it needs at least two" |
| 31 | 735 | `_replan` | 顺序 | f"requirement {rid} is `{req['status']}`; only a plan awaiting approval can be sent back" |
| 32 | 737 | `_replan` | 格式 | "say why the plan should be redone; the planner reads exactly what you write" |
| 33 | 757 | `_accept_delivery` | 顺序 | f"requirement {rid} is `{req['status']}`; only a delivery waiting for the person can be " "accepted" |
| 34 | 771 | `_send_back` | 顺序 | f"requirement {rid} is `{req['status']}`; only a delivery waiting for you can be sent back" |
| 35 | 773 | `_send_back` | 冻结 | f"{rid} was built without a plan and cannot be sent back; write what is wrong as a new " "requirement" |
| 36 | 776 | `_send_back` | 格式 | "say what is wrong; the planner reads exactly what you write" |
| 37 | 790 | `_answer_decision` | 格式 | f"no decision {decision_id}" |
| 38 | 792 | `_answer_decision` | 顺序 | f"{decision_id} was already answered" |
| 39 | 795 | `_answer_decision` | 格式 | f"choice must be 0..{len(options) - 1}" |
| 40 | 802 | `_answer_decision` | 冻结 | "this question is about the requirement, not a task, so a check cannot be added here" |
| 41 | 816 | `_answer_decision` | 顺序 | "that send-back is no longer waiting for this answer" |
| 42 | 849 | `_answer_decision` | 格式 | f"unknown effect {effects[choice]}" |
| 43 | 853 | `_answer_decision` | 格式 | f"effect {effects[choice]} needs a task" |
| 44 | 955 | `_create_task` | 顺序 | f"requirement {rid} is `{req['status']}`; tasks are created only while it is `draft`" |
| 45 | 957 | `_create_task` | 顺序 | "a question to a person on this requirement is still open; wait for the answer" |
| 46 | 959 | `_create_task` | 冻结 | "this requirement already has its task; version 1 allows exactly one task per requirement" |
| 47 | 962 | `_create_task` | 格式 | "a task needs a title and a spec" |
| 48 | 964 | `_create_task` | 冻结 | "a task must name the files it owns, so ownership is never ambiguous" |
| 49 | 968 | `_create_task` | 冻结 | "a task needs at least two acceptance checks the reviewer can test one by one" |
| 50 | 987 | `_create_plan` | 顺序 | f"requirement {rid} is `{req['status']}`; a plan is made only while it is `draft`" |
| 51 | 989 | `_create_plan` | 顺序 | "a question to a person on this requirement is still open; wait for the answer" |
| 52 | 991 | `_create_plan` | 冻结 | "this requirement already has its plan" |
| 53 | 997 | `_create_plan` | 格式 | "a plan needs at least one part" |
| 54 | 1001 | `_create_plan` | 格式 | f"part {i + 1} must be an object" |
| 55 | 1053 | `_create_plan` | 冻结 | "the plan was not created; change these and call create_plan again: " + "; ".join(dict.fromkeys(problems |
| 56 | 1081 | `_create_integration` | 顺序 | f"requirement {rid} is `{req['status']}`" |
| 57 | 1084 | `_create_integration` | 顺序 | f"requirement {rid} has no plan of parts" |
| 58 | 1086 | `_create_integration` | 顺序 | f"requirement {rid} already has its integration task" |
| 59 | 1089 | `_create_integration` | 顺序 | "these parts are not merged into the requirement branch yet: " + ", ".join(left |
| 60 | 1091 | `_create_integration` | 格式 | "the integration task needs the requirement branch's commit" |
| 61 | 1109 | `_rule_dispute` | 顺序 | f"{defect_id} is `{defect['status']}`; only a disputed defect can be ruled on" |
| 62 | 1111 | `_rule_dispute` | 格式 | "give the reason for the ruling" |
| 63 | 1121 | `_rule_dispute` | 格式 | "verdict must be `uphold` or `dismiss`" |
| 64 | 1127 | `_dismiss_defect` | 顺序 | "open defects can be dismissed only while the task waits for a ruling on its rounds" |
| 65 | 1130 | `_dismiss_defect` | 权限 | f"{defect_id} comes from the person's own words; only the person can let it go. " "Call escalate if it should not be fixed." |
| 66 | 1133 | `_dismiss_defect` | 顺序 | f"{defect_id} is disputed; rule on it with rule_dispute" |
| 67 | 1135 | `_dismiss_defect` | 顺序 | f"{defect_id} is `{defect['status']}`; only an open defect can be dismissed" |
| 68 | 1137 | `_dismiss_defect` | 格式 | "give the reason for dismissing it" |
| 69 | 1147 | `_extend_rounds` | 顺序 | "the task is not waiting for a ruling on its rounds" |
| 70 | 1149 | `_extend_rounds` | 格式 | "give the reason for more rounds" |
| 71 | 1158 | `_write_report` | 顺序 | f"requirement {rid} is already delivered; its report is written" |
| 72 | 1160 | `_write_report` | 顺序 | "the person's words on the last delivery are not taken in yet" |
| 73 | 1162 | `_write_report` | 顺序 | f"requirement {rid} is `{req['status']}`; a report is written once its work is merged" |
| 74 | 1165 | `_write_report` | 顺序 | "these tasks are not merged yet: " + ", ".join(unmerged |
| 75 | 1167 | `_write_report` | 顺序 | "the whole has not been reviewed and merged into main yet; the report comes after that" |
| 76 | 1169 | `_write_report` | 格式 | "the report needs text" |
| 77 | 1190 | `_file_feedback` | 格式 | "file at least one defect, or call propose_new_requirement if the words ask for " "something new" |
| 78 | 1198 | `_file_feedback` | 格式 | f"defect {i + 1} must be an object" |
| 79 | 1202 | `_file_feedback` | 格式 | f"defect {i + 1}: say what is wrong and how to see it" |
| 80 | 1205 | `_file_feedback` | 格式 | f"defect {i + 1}: `add_file` must be true or false" |
| 81 | 1208 | `_file_feedback` | 冻结 | f"defect {i + 1}: {file} is not a file of this requirement ({', '.join(files)}). " "Set `add_file` to add it, or call propose_new_requirement if the person asks " "for something new." |
| 82 | 1213 | `_file_feedback` | 格式 | f"defect {i + 1}: name one file, not a directory" |
| 83 | 1223 | `_file_feedback` | 冻结 | f"defect {i + 1}: {check_id} is not an acceptance check of {task['id']}; cite one, or " "`person` for the person's own words. You cannot write checks: they are frozen." |
| 84 | 1248 | `_propose_new_requirement` | 顺序 | "the person already chose to have this reworked here; file the defects" |
| 85 | 1250 | `_propose_new_requirement` | 格式 | "say in one sentence why this is a new requirement" |
| 86 | 1266 | `_void_check` | 格式 | f"{check_id} is not an active acceptance check of {task['id']}" |
| 87 | 1283 | `_alignment` | 顺序 | "the plan is not being checked now" if row is None or row["status"] not in ALIGNING else f"this step of the check is over (it is `{row['status']}`); end your session" |
| 88 | 1291 | `_part` | 格式 | f"{part} is not a part of this plan; the parts are: " + ", ".join(t["id"] for t in self._plan_tasks(rid |
| 89 | 1298 | `_begin_alignment` | 顺序 | f"requirement {rid} is not approved" |
| 90 | 1301 | `_begin_alignment` | 顺序 | f"requirement {rid} has no plan of parts" |
| 91 | 1303 | `_begin_alignment` | 顺序 | f"work on {rid} has started; it is too late to check the plan" |
| 92 | 1305 | `_begin_alignment` | 顺序 | f"{rid}'s plan was checked already" |
| 93 | 1316 | `_flag_issue` | 格式 | "`kind` must be `conflict` or `ambiguity`" |
| 94 | 1318 | `_flag_issue` | 格式 | "say what is wrong and what a user would see" |
| 95 | 1322 | `_flag_issue` | 权限 | f"the quote must be copied exactly from {part}'s spec (at least {MIN_QUOTE} characters)" |
| 96 | 1324 | `_flag_issue` | 权限 | "a conflict quotes the words of the spec it is about, copied exactly" |
| 97 | 1327 | `_flag_issue` | 格式 | "this point is raised already (see `alignment.points`); raise only new ones" |
| 98 | 1329 | `_flag_issue` | 格式 | f"{check_id} is not an acceptance check of {part}" |
| 99 | 1331 | `_flag_issue` | 冻结 | f"at most {MAX_FLAGS} points; keep the ones that would make the code wrong" |
| 100 | 1354 | `_revise_spec` | 格式 | "`old` is the exact text to replace" |
| 101 | 1357 | `_revise_spec` | 格式 | f"`old` must appear exactly once in {part}'s spec; it appears {count} times. Copy it exactly, " "with enough around it to be unique." |
| 102 | 1360 | `_revise_spec` | 冻结 | f"replace only the sentences at fault: at most {MAX_REPLACED} characters, and a third of the " "spec, at once, and no more than that in their place" |
| 103 | 1365 | `_revise_spec` | 冻结 | f"{part}'s spec has been changed enough before work starts; keep the rest as it is" |
| 104 | 1368 | `_revise_spec` | 格式 | "the spec cannot be left empty" |
| 105 | 1371 | `_revise_spec` | 冻结 | "say which points (`flags`, ids like F-1) this revision answers; change only what a point is " "about" |
| 106 | 1376 | `_revise_spec` | 格式 | f"{fid} is not a point raised on {part}" |
| 107 | 1388 | `_answer_flag` | 格式 | f"{flag_id} is not a point raised on this plan" |
| 108 | 1390 | `_answer_flag` | 顺序 | f"{flag_id} was answered already" |
| 109 | 1392 | `_answer_flag` | 格式 | "say in one sentence what you changed, or why you keep the spec as it is" |
| 110 | 1395 | `_answer_flag` | 顺序 | f"to adopt {flag_id}, first revise the spec for it with revise_spec (listing {flag_id} in " "`flags`); otherwise answer with `adopt` false" |
| 111 | 1410 | `_end_alignment` | 顺序 | f"{rid}'s plan is not being checked" |
| 112 | 1438 | `_research_first` | 顺序 | "the person asked to look for existing projects before the plan. Ask your questions first " "if you have any; once you have none left, call request_research with one sentence of " "focus, and end your session. You plan once the re |
| 113 | 1442 | `_research_first` | 顺序 | "the research is under way; end your session, you plan once it is in" |
| 114 | 1448 | `_request_research` | 顺序 | f"requirement {rid} is `{req['status']}`; research comes before the plan" |
| 115 | 1450 | `_request_research` | 权限 | "the person did not ask for research on this requirement; make the plan" |
| 116 | 1452 | `_request_research` | 顺序 | "a question to a person on this requirement is still open; wait for the answer" |
| 117 | 1454 | `_request_research` | 冻结 | "the research was asked for already (see `research` in get_requirement); there is one " "per requirement" |
| 118 | 1457 | `_request_research` | 冻结 | f"`focus` is one sentence, at most {MAX_FOCUS} characters" |
| 119 | 1465 | `_researching` | 顺序 | "the research is over; end your session" |
| 120 | 1494 | `_add_reference` | 格式 | "; ".join(problems |
| 121 | 1506 | `_finish_research` | 格式 | f"`note` is one or two sentences, at most {MAX_RESEARCH_NOTE} characters" |
| 122 | 1509 | `_finish_research` | 格式 | "with no references, say in `note` why nothing fits" |
| 123 | 1521 | `_end_research` | 顺序 | f"{rid} is not being researched" |
| 124 | 1592 | `_start_work` | 权限 | f"requirement {req['id']} is `{req['status']}`; work starts only after a person approves the plan" |
| 125 | 1594 | `_start_work` | 顺序 | "the integration task is created in review; it is never started" |
| 126 | 1597 | `_start_work` | 顺序 | f"{task['id']} waits for the parts it depends on: " + ", ".join(t["id"] for t in waiting |
| 127 | 1599 | `_start_work` | 顺序 | f"{req['id']}'s plan is being checked before work starts (design 5.10); wait for it" |
| 128 | 1607 | `_submit_change` | 顺序 | "the planner must rule on this task's rounds first; stop and let it" |
| 129 | 1611 | `_submit_change` | 顺序 | "defects still open: " + ", ".join(d["id"] for d in still_open) + ". Fix each one and call mark_fixed for it" + (" (or dispute_defect, once per defect)" if can_dispute else "") + " before submitting." |
| 130 | 1616 | `_submit_change` | 顺序 | "defects under dispute: " + ", ".join(d["id"] for d in disputed) + ". The planner rules on them first; end your session now." |
| 131 | 1619 | `_submit_change` | 格式 | "say in one sentence what this change does" |
| 132 | 1629 | `_record_change` | 顺序 | f"{author} has not called submit_change for {task['id']}" |
| 133 | 1631 | `_record_change` | 格式 | "a change needs a commit" |
| 134 | 1649 | `_record_main_merged` | 顺序 | "only the integration task's branch takes main in" |
| 135 | 1652 | `_record_main_merged` | 格式 | "a change needs a commit" |
| 136 | 1663 | `_record_main_merged` | 顺序 | "no send-back waits to be taken in" |
| 137 | 1672 | `_record_conflict` | 顺序 | "only the integration task's branch takes main in" |
| 138 | 1676 | `_record_conflict` | 格式 | "name the conflicted files" |
| 139 | 1680 | `_record_conflict` | 顺序 | "no send-back waits to be taken in" |
| 140 | 1691 | `_mark_fixed` | 顺序 | f"{defect_id} is `{defect['status']}`, not `open`" |
| 141 | 1693 | `_mark_fixed` | 格式 | "say what you changed to fix it" |
| 142 | 1702 | `_dispute_defect` | 权限 | f"{defect_id} comes from the person's own words and cannot be disputed. If it cannot be " "done, call escalate and let the person decide." |
| 143 | 1705 | `_dispute_defect` | 冻结 | f"{defect_id} was disputed once already; each defect may be disputed only once" |
| 144 | 1707 | `_dispute_defect` | 顺序 | f"{defect_id} is `{defect['status']}`; only an open defect can be disputed" |
| 145 | 1709 | `_dispute_defect` | 格式 | "say why the defect is wrong or out of scope" |
| 146 | 1719 | `_report_defect` | 冻结 | f"{check_id} is not an acceptance check of {task['id']}. A defect must cite the " "check it violates; if no check covers the problem, call escalate instead." |
| 147 | 1723 | `_report_defect` | 冻结 | f"{file} is not one of this task's files: {files}. If the problem lies outside them, " "call escalate instead." |
| 148 | 1726 | `_report_defect` | 格式 | "say what is wrong and how to reproduce it" |
| 149 | 1740 | `_verify_fix` | 顺序 | f"{defect_id} is `{defect['status']}`; only a defect marked `fixed` can be verified" |
| 150 | 1742 | `_verify_fix` | 格式 | "`passed` must be true or false" |
| 151 | 1768 | `_finish_review` | 顺序 | "verify these fixes first with verify_fix: " + ", ".join(d["id"] for d in unverified |
| 152 | 1772 | `_finish_review` | 顺序 | "cannot approve while defects are open or disputed: " + ", ".join(d["id"] for d in blocking |
| 153 | 1776 | `_finish_review` | 格式 | "verdict must be `approve` or `request_changes`" |
| 154 | 1778 | `_finish_review` | 格式 | "request_changes needs at least one open defect; report it with report_defect" |
| 155 | 1801 | `_escalate` | 顺序 | f"requirement {rid} is finished" |
| 156 | 1803 | `_escalate` | 格式 | "write the question" |
| 157 | 1805 | `_escalate` | 权限 | "only the system attaches details to a question" |
| 158 | 1822 | `_escalate` | 冻结 | f"give the person at least {['no', 'one', 'two'][needed]} options to choose from.{dropped}" |
| 159 | 1828 | `_escalate` | 顺序 | f"task {task_id} is `{task['status']}`" |
| 160 | 1856 | `_raise_decision` | 顺序 | f"requirement {rid} is already waiting for a person" |
| 161 | 1881 | `_merge` | 顺序 | f"task {task['id']} is `{task['status']}`; only an accepted task can be merged" |
| 162 | 1924 | `_begin_session` | 顺序 | f"requirement {rid} is finished; no session starts on it" |
| 163 | 1926 | `_begin_session` | 顺序 | f"task {ctx.task_id} is `{self._task(ctx.task_id)['status']}`; no session starts on it" |
| 164 | 1966 | `_end_session` | 格式 | "unknown session token" |
| 165 | 1982 | `_end_session` | 格式 | "limited must be `timed` or `balance`" |

# 死路清单

"死路"指：agent 或人撞上之后，没有不经过人的出路，或者根本没有出路。前 3 条不是拒绝，是悄悄发生的，所以不在上面的表里。

| 编号 | 死路 | 撞上的角色 | 位置 | 现在的出路 |
|---|---|---|---|---|
| D1 | 存储提交时丢掉清单外的改动，流程照常继续 | 实现者 | `gitops.py` `commit_submission`（219 行附近）、`commit_merge`（323 行附近）；`scheduler.py` 1061、1098 行 | 没有 |
| D2 | 规划者写给人的选项，存储一律按"继续"处理；裁决轮数时规划者自己的选项被悄悄换掉 | 规划者、人 | `store.py` `_escalate` 1816、1823 行 | 没有，人的选择不起作用 |
| D3 | 人补的话直接存成检查项，规划者没有机会据此调整计划 | 人 | `store.py` `_approve_plan` 673 行；`_answer_decision` 802 行（需求级的提问连检查项都加不了） | 没有 |
| D4 | 计划建好之后，任何角色都不能改任务、文件清单和依赖关系 | 规划者 | `store.py` 955–959、987–991 行（序号 44、46、50、52） | 没有。唯一的例外是交付后打回时的 `add_file` |
| D5 | 检查项冻结：规划者不能加、不能改，只能在处理打回时作废一条 | 规划者 | `store.py` 1223 行（序号 83） | 只能问人，由人在回答时加 |
| D6 | 一个文件只能属于一个部分。别的部分需要改它时，改动被丢掉 | 实现者 | `store.py` 1047 行（序号 55）加上 D1 | 等整体检查时返工 |
| D7 | 验收者发现的问题不属于任何一条检查项，就不能提缺陷 | 验收者 | `store.py` 1719 行（序号 146） | 只能问人 |
| D8 | 验收者发现的问题在清单外的文件里，就不能提缺陷 | 验收者 | `store.py` 1723 行（序号 147） | 只能问人 |
| D9 | 实现者对同一个缺陷只能提一次异议 | 实现者 | `store.py` 1705 行（序号 143） | 只能问人 |
| D10 | 同一个缺陷修了两次没过，存储直接问人，不经过规划者 | 人 | `store.py` 1750 行（`MAX_FAILED_FIXES = 2`） | 人来选：再修、放行、终止 |
| D11 | 连续两次会话没有进展，存储直接问人 | 人 | `store.py` 1993 行附近（`MAX_STALLS = 2`） | 人来选：再试、终止 |
| D12 | 实现者和验收者没有通往规划者的通道。实现者只有"对缺陷提异议"，验收者只有开工前的对齐 | 实现者、验收者 | `tools.py` `BY_PURPOSE`（228 行） | 其余的意外全部只能问人 |
| D13 | 人在批准计划之后、交付之前，没有主动说话的入口，只能等被问到 | 人 | `store.py` `ALLOWED`（149 行附近）：人只有提交、批准、重新规划、回答、接受、打回六个动作 | 没有 |
| D14 | 开工前修订任务说明有上限（一次最多 600 字符且不超过三分之一，只能回应疑点），而且只在对齐阶段可用 | 规划者 | `store.py` 1360、1365、1371 行（序号 102、103、105） | 没有。评测里对齐是关着的，所以规划者完全不能改说明 |

存储的拒绝提示里有 4 处直接写着"改为向人提问"（序号 65、142、146、147）。也就是说，现在的设计把"问人"当成了过程类问题的默认出口。

现有代码里还有一条和"自由留言板"直接相反的原则，写在 `store.py` 1752 行和 2000 行的注释里：agent 只读人回答过的问题，一个 agent 写的话不能传到另一个 agent 那里。
