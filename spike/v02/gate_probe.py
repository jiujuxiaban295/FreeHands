"""Spike for C14: what happens without the cross-requirement file gate (design 7.6, R12)?

Four follow-up requirements on the pomodoro built in the direction-5 end-to-end run
(replay-inputs/pomodoro-refs/repo.bundle). All of them touch the same files (js/core.js, js/app.js,
index.html, styles.css, tests/). Without the gate they are developed at once, each from the same main;
then every pair is merged the way the scheduler would bring them into main, one after the other.

    python3 spike/v02/gate_probe.py develop <work dir>     4 dsh sessions at once, one per requirement
    python3 spike/v02/gate_probe.py merge <work dir>       every pair: conflicts? if clean, do the tests pass?
    python3 spike/v02/gate_probe.py resolve <work dir>     a dsh session resolves each conflicted pair

The dsh sessions are plain implementers (no ontology surface: the question is about git and code, not
about the store); FreeHands' part, committing only what the session wrote, is done here. develop and
resolve COST REAL TOKENS (DeepSeek). merge costs nothing.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from freehands.adapters import dsh as dsh_adapter  # noqa: E402

BUNDLE = os.path.join(HERE, "replay-inputs", "pomodoro-refs", "repo.bundle")
REQS = {
    "weekly": "加一个“本周统计”：在页面上显示最近 7 天每天完成的番茄数，用简单的柱状图，数据保存在本地，刷新后还在。",
    "tasks": "加一个任务列表：可以添加、删除任务，选一个当前任务；一次专注自然完成时，给当前任务记一个番茄，并在列表里显示每个任务的番茄数。",
    "sounds": "长休息的默认时长改成 20 分钟；设置里可以在三种提示音之间选择（铃声、木鱼、电子音），选择保存在本地。",
    "english": "加英文界面：设置里可以在中文和英文之间切换，界面上所有文字（按钮、阶段名、提示、设置项）都跟着切换，选择保存在本地。",
}
IMPLEMENT = ("你在一个已有的番茄钟网页项目里工作：纯前端，`js/core.js` 是不碰 DOM 的计时核心，`js/app.js` 是界面，"
             "`index.html`、`styles.css` 是页面，`tests/` 用 Node 自带的 node:test。需求：{req}\n\n"
             "改好代码，为新行为补上 node:test 测试，运行 `node --test` 确认全部通过。不要运行 git 命令。"
             "完成后用一两句话说明改了什么。")
RESOLVE = ("你在一个番茄钟网页项目里工作。两个需求是同时、各自从同一个版本开发的，现在合在一起时 git 报了冲突，"
           "冲突标记（<<<<<<< ======= >>>>>>>）还留在文件里。\n\n需求一（已经在主分支上）：{a}\n需求二（正在合进来）：{b}\n\n"
           "冲突的文件：{files}\n\n把冲突解决掉，两个需求的功能都要保留，并且能一起工作。不要删掉任何一边的测试。"
           "解决后运行 `node --test`，确认全部通过；如果合在一起后有测试失败，就修到通过。不要运行 git 命令。"
           "完成后用一两句话说明怎么解决的。")


def sh(cwd: str, *cmd: str, check: bool = True, timeout: float = 300) -> subprocess.CompletedProcess:
    p = subprocess.run(list(cmd), cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed in {cwd}: {p.stderr[-500:]}")
    return p


def git(cwd: str, *args: str, check: bool = True) -> str:
    return sh(cwd, "git", "-c", "user.name=gate-probe", "-c", "user.email=gate-probe@example.invalid",
              *args, check=check).stdout.strip()


def clone(dest: str) -> None:
    if not os.path.exists(dest):
        sh(os.path.dirname(dest), "git", "clone", "-q", BUNDLE, dest)
        git(dest, "checkout", "-q", "-B", "main", "HEAD")


def node_tests(cwd: str) -> dict:
    p = sh(cwd, "node", "--test", check=False, timeout=300)
    text = p.stdout + p.stderr
    num = lambda k: int(m.group(1)) if (m := re.search(rf"^ℹ {k} (\d+)", text, re.M)) else None  # noqa: E731
    syntax = [f for f in ("js/core.js", "js/app.js") if os.path.exists(os.path.join(cwd, f)) and
              sh(cwd, "node", "--check", f, check=False).returncode != 0]
    return {"rc": p.returncode, "tests": num("tests"), "pass": num("pass"), "fail": num("fail"), "syntax_errors": syntax,
            "failing": re.findall(r"^not ok \d+ - (.+)$", text, re.M)[:10]}


def run_dsh(cwd: str, prompt: str, raw: str, timeout: float = 1500) -> dict:
    started = time.time()
    cmd = [dsh_adapter.binary(), "headless", "--json", prompt]
    with open(raw, "w", encoding="utf-8") as out:
        try:
            p = subprocess.run(cmd, cwd=cwd, stdout=out, stderr=subprocess.PIPE, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
            code, stderr, cut = p.returncode, p.stderr, False
        except subprocess.TimeoutExpired as e:
            code, stderr, cut = -1, (e.stderr or b"").decode() if isinstance(e.stderr, bytes) else (e.stderr or ""), True
    events = []
    with open(raw, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    run = dsh_adapter.parse(code, events, stderr, cut)
    return {"ok": run.ok, "seconds": round(time.time() - started), "tokens_in": run.tokens_in,
            "tokens_cached": run.tokens_cached, "tokens_out": run.tokens_out, "error": run.error[:300],
            "text": run.text[-400:]}


def develop(work: str) -> None:
    os.makedirs(work, exist_ok=True)
    base = os.path.join(work, "base")
    clone(base)
    results: dict = {}

    def one(key: str) -> None:
        d = os.path.join(work, f"req-{key}")
        clone(d)
        git(d, "checkout", "-q", "-B", f"req/{key}", "main")
        r = run_dsh(d, IMPLEMENT.format(req=REQS[key]), os.path.join(work, f"raw-{key}.jsonl"))
        git(d, "add", "-A")
        git(d, "commit", "-q", "--allow-empty", "-m", f"{key}: {REQS[key][:40]}")
        r["diff"] = git(d, "diff", "--shortstat", "main", "HEAD")
        r["files"] = [f for f in git(d, "diff", "--name-only", "main", "HEAD").split("\n") if f]
        r["tests_after"] = node_tests(d)
        results[key] = r
        print(f"[{time.strftime('%H:%M:%S')}] {key}: ok={r['ok']} {r['seconds']}s in={r['tokens_in']:,} "
              f"files={r['files']} tests={r['tests_after']['pass']}/{r['tests_after']['tests']} {r['error'][:120]}",
              flush=True)

    threads = [threading.Thread(target=one, args=(k,), daemon=True) for k in REQS]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            t.join(timeout=0.5)
    json.dump(results, open(os.path.join(work, "develop.json"), "w"), ensure_ascii=False, indent=1)


def conflict_stats(cwd: str) -> dict:
    files = [f for f in git(cwd, "diff", "--name-only", "--diff-filter=U").split("\n") if f]
    hunks, lines = 0, 0
    for f in files:
        inside = False
        for line in open(os.path.join(cwd, f), encoding="utf-8", errors="replace"):
            if line.startswith("<<<<<<<"):
                hunks, inside = hunks + 1, True
            elif line.startswith(">>>>>>>"):
                inside = False
            elif inside and not line.startswith("======="):
                lines += 1
    return {"files": files, "hunks": hunks, "lines": lines}


def pair_tree(work: str, a: str, b: str) -> str:
    """main with `a` merged in (it reached main first), and `b` being merged: the state the scheduler meets."""
    d = os.path.join(work, f"pair-{a}-{b}")
    if os.path.exists(d):
        sh(work, "rm", "-rf", d)
    clone(d)
    for k in (a, b):
        git(d, "fetch", "-q", os.path.join(work, f"req-{k}"), f"req/{k}:req/{k}")
    git(d, "merge", "-q", "--no-ff", "--no-edit", f"req/{a}")
    return d


def merge(work: str) -> None:
    dev = json.load(open(os.path.join(work, "develop.json"), encoding="utf-8"))
    results = []
    for a, b in itertools.combinations(REQS, 2):
        d = pair_tree(work, a, b)
        p = sh(d, "git", "-c", "user.name=gate-probe", "-c", "user.email=gate-probe@example.invalid", "merge", "--no-ff",
               "--no-edit", f"req/{b}", check=False)
        row = {"first": a, "second": b, "shared_files": sorted(set(dev[a]["files"]) & set(dev[b]["files"]))}
        if p.returncode == 0:
            row.update({"conflict": False, "tests": node_tests(d),
                        "expected_tests": (dev[a]["tests_after"]["tests"] or 0) + (dev[b]["tests_after"]["tests"] or 0)})
        else:
            row.update({"conflict": True, **conflict_stats(d)})
        results.append(row)
        t = row.get("tests") or {}
        print(f"{a} + {b}: shared={row['shared_files']} conflict={row['conflict']} "
              + (f"files={row['files']} hunks={row['hunks']} lines={row['lines']}" if row["conflict"]
                 else f"tests rc={t['rc']} {t['pass']}/{t['tests']} syntax={t['syntax_errors']} failing={t['failing'][:3]}"),
              flush=True)
    json.dump(results, open(os.path.join(work, "merge.json"), "w"), ensure_ascii=False, indent=1)


def resolve(work: str) -> None:
    merged = json.load(open(os.path.join(work, "merge.json"), encoding="utf-8"))
    dev = json.load(open(os.path.join(work, "develop.json"), encoding="utf-8"))
    todo = [r for r in merged if r["conflict"]]
    results: dict = {}

    def one(row: dict) -> None:
        a, b = row["first"], row["second"]
        d = pair_tree(work, a, b)
        sh(d, "git", "-c", "user.name=gate-probe", "-c", "user.email=gate-probe@example.invalid", "merge", "--no-ff",
           "--no-edit", f"req/{b}", check=False)
        r = run_dsh(d, RESOLVE.format(a=REQS[a], b=REQS[b], files="、".join(row["files"])),
                    os.path.join(work, f"raw-resolve-{a}-{b}.jsonl"))
        left = sh(d, "git", "grep", "-l", "-E", "^(<<<<<<<|>>>>>>>)", check=False).stdout.split()
        r.update({"markers_left": left, "tests": node_tests(d),
                  "expected_tests": (dev[a]["tests_after"]["tests"] or 0) + (dev[b]["tests_after"]["tests"] or 0),
                  "diff_vs_both": git(d, "diff", "--shortstat", f"req/{b}")})
        results[f"{a}+{b}"] = r
        t = r["tests"]
        print(f"[{time.strftime('%H:%M:%S')}] resolve {a}+{b}: ok={r['ok']} {r['seconds']}s in={r['tokens_in']:,} "
              f"markers_left={left} tests rc={t['rc']} {t['pass']}/{t['tests']} (both had {r['expected_tests']}) "
              f"failing={t['failing'][:3]}", flush=True)

    threads = [threading.Thread(target=one, args=(row,), daemon=True) for row in todo]
    for i in range(0, len(threads), 3):  # at most 3 at once, as the scheduler's default cap
        batch = threads[i:i + 3]
        for t in batch:
            t.start()
        for t in batch:
            while t.is_alive():
                t.join(timeout=0.5)
    json.dump(results, open(os.path.join(work, "resolve.json"), "w"), ensure_ascii=False, indent=1)


CHAIN_RESOLVE = ("你在一个番茄钟网页项目里工作。几个需求是同时、各自从同一个版本开发的，前面的已经合进了主分支，"
                 "现在合进下一个时 git 报了冲突，冲突标记（<<<<<<< ======= >>>>>>>）还留在文件里。\n\n"
                 "已经在主分支上的需求：\n{done}\n\n正在合进来的需求：{b}\n\n冲突的文件：{files}\n\n"
                 "把冲突解决掉，所有需求的功能都要保留，并且能一起工作。不要删掉任何一边的测试。"
                 "解决后运行 `node --test`，确认全部通过；如果合在一起后有测试失败，就修到通过。不要运行 git 命令。"
                 "完成后用一两句话说明怎么解决的。")


def chain(work: str) -> None:
    """The four reach main one after the other, in the order they finished: each merge meets everything
    merged before it, which is what four requirements developed at once would meet."""
    dev = json.load(open(os.path.join(work, "develop.json"), encoding="utf-8"))
    order = sorted(dev, key=lambda k: dev[k]["seconds"])
    d = os.path.join(work, "chain")
    if os.path.exists(d):
        sh(work, "rm", "-rf", d)
    clone(d)
    for k in order:
        git(d, "fetch", "-q", os.path.join(work, f"req-{k}"), f"req/{k}:req/{k}")
    steps, done = [], []
    for k in order:
        p = sh(d, "git", "-c", "user.name=gate-probe", "-c", "user.email=gate-probe@example.invalid", "merge", "--no-ff",
               "--no-edit", f"req/{k}", check=False)
        step = {"merge": k, "after": list(done), "conflict": p.returncode != 0}
        if step["conflict"]:
            step.update(conflict_stats(d))
            r = run_dsh(d, CHAIN_RESOLVE.format(done="\n".join(f"- {REQS[x]}" for x in done), b=REQS[k],
                                                files="、".join(step["files"])),
                        os.path.join(work, f"raw-chain-{k}.jsonl"))
            step["resolve"] = r
            step["markers_left"] = sh(d, "git", "grep", "-l", "-E", "^(<<<<<<<|>>>>>>>)", check=False).stdout.split()
            git(d, "add", "-A")
            git(d, "commit", "-q", "--no-edit")
        done.append(k)
        step["tests"] = node_tests(d)
        step["expected_tests"] = 40 + sum((dev[x]["tests_after"]["tests"] or 40) - 40 for x in done)
        steps.append(step)
        t, r = step["tests"], step.get("resolve") or {}
        print(f"[{time.strftime('%H:%M:%S')}] chain +{k}: conflict={step['conflict']} "
              + (f"files={step['files']} hunks={step['hunks']} lines={step['lines']} resolve {r.get('seconds')}s "
                 f"in={r.get('tokens_in', 0):,} markers_left={step['markers_left']} " if step["conflict"] else "")
              + f"tests rc={t['rc']} {t['pass']}/{t['tests']} (expected {step['expected_tests']}) failing={t['failing'][:3]}",
              flush=True)
    json.dump(steps, open(os.path.join(work, "chain.json"), "w"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    modes = {"develop": develop, "merge": merge, "resolve": resolve, "chain": chain}
    if len(sys.argv) != 3 or sys.argv[1] not in modes:
        print(__doc__)
        sys.exit(2)
    modes[sys.argv[1]](os.path.abspath(sys.argv[2]))
