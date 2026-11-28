"""Real-harness probe 2: can the planner (agy) turn a big requirement into a good task graph?

Four requirements of different shapes, each planned by a fresh agy session over ACP, with the
prototype create_plan tool (plan_server.py) in place of v0.1's create_task:

  ds      a data-science project in an empty repository (the shape of the 5.8 example)
  ledger  a command-line tool in an empty repository
  small   a requirement that should NOT be split (the v0.1 pagination function)
  export  a feature on an existing code base (a copy of FreeHands): shared files must be assigned

All four run at once (more agy concurrency evidence). A question to a person is a valid outcome; it
is recorded, answered with its first option, and the requirement is planned once more with the
answer. COSTS REAL TOKENS (agy).

Run:  python3 spike/v02/plan_probe.py <empty dir>
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import realrun  # noqa: E402  (applies the cancel / goal-error hooks)
from realrun import ROOT, base, dump, prompts  # noqa: E402
from freehands import adapters, gitops  # noqa: E402
from freehands.adapters import acp  # noqa: E402

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plan_server.py")
acp.server_spec = lambda: (sys.executable, [SERVER])  # the ACP adapter attaches the prototype surface
acp.TOOLS["create_plan"] = {}  # so its policy approves the new tool like any ontology tool

PLAN_V2 = (
    "You are the planner agent in a multi-agent workflow, and the only one who talks to the person. "
    + prompts.COMMON + " Call get_requirement first. The current directory is the project as it stands; you may "
    "read files to understand it, but do not run shell commands and do not create or change files. If the "
    "requirement is ambiguous in a way that would change the plan, call escalate with the concrete options. "
    "Otherwise make the plan with one create_plan call. A plan is a set of parts. Parts with no dependency "
    "between them are developed at the same time by different implementers, each in its own copy of the "
    "repository, who never talk to each other: all they know is their own part's spec, the titles and specs of "
    "the parts it depends on, and the code those parts left in the repository. So: split only where parts can "
    "really be built independently, and keep a requirement that is small or tightly coupled as ONE part; put "
    "every interface several parts rely on (names, signatures, data formats) into a part that the others depend "
    "on, and write it out in that part's spec; give every file to exactly one part, including shared ones such "
    "as dependency lists, package __init__ files and test helpers, and say in the spec of a part that needs a "
    "change to a file it does not own how the owner provides it; mark review_first only on a foundation that "
    "several parts build on. When every part is in, one review of the whole covers all checks and one "
    "implementer fixes what it finds across all files. Write acceptance checks a reviewer can test one by one, "
    "one observable behaviour each, in the language of the requirement; do not add requirements the person did "
    "not ask for. Fill `summary` for the person, who approves the plan from it, in their language, short "
    "sentences, Markdown, no ids and no code: one or two sentences on what will be built; the parts in plain "
    "words, which wait for which and what each is responsible for; the decisions you made that they did not "
    "state; anything beyond what they literally asked for, so they can strike it out. Reply with the number of "
    "parts only.")

REQUIREMENTS = {
    "ds": ("我有一份每天的销量数据，列是 date、store、units，大约 10 家门店、两年。仓库里现在还没有数据，先生成一份"
           "模拟数据（有周季节性和趋势）用来跑通。帮我做一个小项目：读数据，按门店整理成日度时间序列；用两种方法预测未来 "
           "14 天，一种是季节性朴素法（用上周同一天），一种是带星期哑变量和线性趋势的回归；用最后 28 天滚动回测，算每家"
           "门店的 MAPE 和 RMSE；用 Diebold-Mariano 检验看两种方法的误差差异是否显著；最后生成一份 Markdown 报告，"
           "带每家门店的指标表和一张两种方法误差对比的图，再打包成一个 zip 交付包。用 Python，依赖尽量少，"
           "每部分都要有测试。"),
    "ledger": ("做一个命令行记账工具 ledger：可以记一笔收入或支出（日期、金额、币种、分类、备注），列出某段时间的记录，"
               "按月和按分类汇总；支持多币种，汇率从一个本地的汇率文件读，汇总时统一换算成人民币；可以导出成 CSV，"
               "也能从同样格式的 CSV 导入，导入时跳过重复的记录；数据存在一个本地 JSON 文件里。用 Python 标准库，"
               "要有测试。"),
    "small": "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。",
    "export": ("给 freehands 加一个导出功能：命令行 `freehands export <需求号> [--out 文件]`，把一个需求的所有内容"
               "（需求原话、人的意见、任务、检查项、变更、缺陷、待决事项和回答、每个会话的用量）导出成一个 JSON 文件；"
               "网页版的需求页上加一个“导出”按钮，下载同样的 JSON。导出不能包含会话令牌。补上测试。"),
}


def project_dir(work: str, key: str) -> str:
    path = os.path.join(work, "projects", key)
    if key == "export":
        if not os.path.exists(path):
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", ROOT, path], check=True)
    else:
        gitops.init_repo(path)
    return path


def plan_once(work: str, key: str, text: str, answers: list, attempt: int) -> dict:
    d = os.path.join(work, key)
    os.makedirs(d, exist_ok=True)
    req = os.path.join(d, f"requirement-{attempt}.json")
    out, logf = os.path.join(d, f"plan-{attempt}.json"), os.path.join(d, f"calls-{attempt}.jsonl")
    with open(req, "w", encoding="utf-8") as f:
        json.dump({"text": text, "human_answers": answers}, f, ensure_ascii=False)
    cancel = threading.Event()
    realrun._local.cancel, realrun._local.goal_errors = cancel, []
    launch = base.Launch(cwd=project_dir(work, key), prompt=PLAN_V2, role="planner", purpose="plan", writable=False,
                         mcp_env={"PLAN_REQ": req, "PLAN_OUT": out, "PLAN_LOG": logf},
                         raw_path=os.path.join(d, f"raw-{attempt}.jsonl"),
                         goal=lambda: os.path.exists(out) or os.path.exists(out + ".question"),
                         nudge=prompts.CONTINUE, max_nudges=2, stall=900, churn=2400)
    run = adapters.run("agy", launch)
    calls = [json.loads(l) for l in open(logf, encoding="utf-8")] if os.path.exists(logf) else []
    result = {"key": key, "attempt": attempt, "ok": run.ok, "seconds": round(run.seconds), "tokens_in": run.tokens_in,
              "tokens_cached": run.tokens_cached, "tokens_out": run.tokens_out, "nudges": run.nudges,
              "error": run.error[:500], "final_text": run.text[-300:],
              "refusals": [c["refused"] for c in calls if c["tool"] == "create_plan" and not c["ok"]],
              "plan": json.load(open(out, encoding="utf-8")) if os.path.exists(out) else None,
              "question": json.load(open(out + ".question", encoding="utf-8")) if os.path.exists(out + ".question") else None}
    print(f"[{time.strftime('%H:%M:%S')}] {key}#{attempt}: ok={run.ok} {run.seconds:.0f}s in={run.tokens_in:,} "
          f"refusals={len(result['refusals'])} parts={len(result['plan']['tasks']) if result['plan'] else '-'} "
          f"question={'yes' if result['question'] else 'no'} {run.error[:160]}", flush=True)
    return result


def plan(work: str, key: str, results: dict) -> None:
    text = REQUIREMENTS[key]
    tries = [plan_once(work, key, text, [], 1)]
    q = tries[-1]["question"]
    if q and q.get("options"):  # answered as a person might: the first option, stated as such
        answer = [{"question": q["question"], "choice": q["options"][0], "note": ""}]
        tries.append(plan_once(work, key, text, answer, 2))
    results[key] = tries


def main() -> None:
    work = os.path.abspath(sys.argv[1])
    os.makedirs(work, exist_ok=True)
    keys = sys.argv[2:] or list(REQUIREMENTS)
    results: dict = {}
    threads = [threading.Thread(target=plan, args=(work, k, results), daemon=True) for k in keys]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            t.join(timeout=0.5)
    dump(os.path.join(work, "plans.json"), {"requirements": REQUIREMENTS, "results": results})
    print("written", os.path.join(work, "plans.json"))


if __name__ == "__main__":
    main()
