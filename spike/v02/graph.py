"""v0.2 spike 3: the task graph's rules and the concurrent loop's behaviour, as a pure model (no git, no
harness). It checks the design's logic, not the code.

  P   create_plan's checks: dependencies inside the plan, no cycle, no overlapping ownership. The
      overlap rule is tried as the design states it (equal, or under a `dir/`) and with the two gaps
      spike 1 found (a file named like a directory another task writes into; names equal but for case).
  S   The loop of 7.6 on the graph of 5.8, cap 3, with a "review before release" foundation and one
      development task that asks a person. Does every unrelated task go on, does the integration
      task wait, when does the loop exit 3, and how long is the whole thing next to one-at-a-time?

Run:  python3 spike/v02/graph.py
"""

from __future__ import annotations

import posixpath


# --- P: create_plan checks ----------------------------------------------------------------------

def overlaps_design(a: str, b: str) -> bool:
    """5.2 as written: equal, or one is a `dir/` the other lies under."""
    return a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def overlaps_fixed(a: str, b: str) -> bool:
    """Compare case-folded, and treat every entry as a path whose parents are directories: `pkg` (a file)
    and `pkg/x.py` cannot both exist."""
    a, b = a.casefold().rstrip("/"), b.casefold().rstrip("/")
    return a == b or b.startswith(a + "/") or a.startswith(b + "/")


def cycle(deps: dict[str, list[str]]) -> list[str] | None:
    """A cycle as a list of names, or None (Kahn's algorithm, then walk what is left)."""
    indeg = {t: 0 for t in deps}
    for t, ds in deps.items():
        for d in ds:
            indeg[t] += 1
    ready = [t for t, n in indeg.items() if n == 0]
    done = set()
    while ready:
        t = ready.pop()
        done.add(t)
        for u, ds in deps.items():
            if t in ds:
                indeg[u] -= 1
                if indeg[u] == 0:
                    ready.append(u)
    left = [t for t in deps if t not in done]
    if not left:
        return None
    path, t = [], left[0]
    while t not in path:  # follow an unfinished dependency until we come round
        path.append(t)
        t = next(d for d in deps[t] if d not in done)
    return path[path.index(t):] + [t]


def check_plan(tasks: dict[str, dict], overlaps=overlaps_fixed, within: bool = False) -> list[str]:
    problems = []
    for name, t in tasks.items():
        for d in t["deps"]:
            if d not in tasks:
                problems.append(f"{name} depends on {d}, which is not in this plan")
    if not problems:
        c = cycle({n: t["deps"] for n, t in tasks.items()})
        if c:
            problems.append("dependencies go round: " + " -> ".join(c))
    names = list(tasks)
    if within:  # the same rule inside one task's own list: `app.py` + `App.py`, `pkg` + `pkg/x.py`
        for a in names:
            fs = tasks[a]["files"]
            for i, fa in enumerate(fs):
                for fb in fs[i + 1:]:
                    if overlaps(fa, fb):
                        problems.append(f"{a} lists {fa} and {fb}, which are the same place on disk")
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            for fa in tasks[a]["files"]:
                for fb in tasks[b]["files"]:
                    if overlaps(posixpath.normpath(fa) + ("/" if fa.endswith("/") else ""),
                                posixpath.normpath(fb) + ("/" if fb.endswith("/") else "")):
                        problems.append(f"{a} and {b} both own {fa} / {fb}")
    return problems


def p() -> None:
    base = {"skeleton": {"deps": [], "files": ["api.py"]}, "a": {"deps": ["skeleton"], "files": ["a.py"]}}
    cases = {
        "the 5.8 example": {"s": {"deps": [], "files": ["data.py"]}, "a": {"deps": ["s"], "files": ["a.py"]},
                            "b": {"deps": ["s"], "files": ["b.py"]}, "st": {"deps": ["s"], "files": ["stats/"]},
                            "r": {"deps": ["a", "b", "st"], "files": ["report.py"]}},
        "dependency outside the plan": {**base, "x": {"deps": ["nope"], "files": ["x.py"]}},
        "a cycle": {"x": {"deps": ["z"], "files": ["x.py"]}, "y": {"deps": ["x"], "files": ["y.py"]},
                    "z": {"deps": ["y"], "files": ["z.py"]}},
        "same file": {**base, "b": {"deps": [], "files": ["api.py"]}},
        "file under a dir/": {**base, "b": {"deps": [], "files": ["pkg/"]}, "c": {"deps": [], "files": ["pkg/x.py"]}},
        "file `pkg` vs `pkg/x.py`": {**base, "b": {"deps": [], "files": ["pkg"]}, "c": {"deps": [], "files": ["pkg/x.py"]}},
        "Config.py vs config.py": {**base, "b": {"deps": [], "files": ["Config.py"]}, "c": {"deps": [], "files": ["config.py"]}},
    }
    print("P create_plan checks              design rule            with the two fixes")
    for label, plan in cases.items():
        d = check_plan(plan, overlaps_design)
        f = check_plan(plan, overlaps_fixed)
        print(f"  {label:32} {'refused' if d else 'accepted':22} {'refused' if f else 'accepted'}"
              + (f"   ({f[0]})" if f else ""))


# --- S: the loop ----------------------------------------------------------------------------------

class Task:
    def __init__(self, name, deps, minutes, review_first=False, asks_at=None, answered_at=None, rework=0):
        self.name, self.deps, self.minutes, self.review_first = name, deps, minutes, review_first
        self.asks_at, self.answered_at = asks_at, answered_at  # a question at this minute, answered at that one
        self.rework_rounds = rework  # review-before-release rounds of rework
        self.status, self.busy_until, self.log = "todo", None, []


def simulate(cap=3, trace=True, ask=True):
    """Minutes of wall time. Agent sessions: develop = task.minutes; review 4; rework 3; integration review
    5, integration rework 6 (one round), report 2. The loop runs every minute (a coarse 7.6)."""
    T = {
        "T-1": Task("数据和接口", [], 10, review_first=True, rework=1),
        "T-2": Task("模型 A", ["T-1"], 20, asks_at=25 if ask else None, answered_at=60),
        "T-3": Task("模型 B", ["T-1"], 25),
        "T-4": Task("统计检验", ["T-1"], 15),
        "T-5": Task("报告和交付包", ["T-2", "T-3", "T-4"], 10),
    }
    integ = {"status": "absent", "until": None, "round": 0}
    t, events, exit_waits = 0, [], []

    def say(msg):
        events.append(f"  {t:4d}  {msg}")

    def running():
        return sum(1 for x in T.values() if x.busy_until is not None) + (integ["until"] is not None)

    def depends_on(x, y):  # does x (transitively) depend on y
        return any(d == y.name or depends_on(T[d], y) for d in x.deps) if hasattr(x, "deps") else False

    waiting = lambda: [x for x in T.values() if x.status == "escalated"]  # noqa: E731
    while t < 1000:
        # finish sessions
        for x in T.values():
            if x.busy_until is not None and t >= x.busy_until:
                x.busy_until = None
                if x.status == "in_progress":
                    x.status = "in_review" if x.review_first else "developed"
                    say(f"{x.name} 写完" + ("，送验收" if x.review_first else ""))
                elif x.status == "in_review":
                    if x.rework_rounds:
                        x.rework_rounds -= 1
                        x.status = "rework"
                        say(f"{x.name} 验收要求修改")
                    else:
                        x.status = "accepted"
                        say(f"{x.name} 先验收通过")
                elif x.status == "rework":
                    x.status = "in_review"
        if integ["until"] is not None and t >= integ["until"]:
            integ["until"] = None
            if integ["status"] == "in_review":
                integ["status"] = "rework" if integ["round"] == 0 else "accepted"
                say("集成验收" + ("发现跨部分的问题，返工" if integ["round"] == 0 else "通过"))
            elif integ["status"] == "rework":
                integ["round"] += 1
                integ["status"] = "in_review"
            elif integ["status"] == "report":
                integ["status"] = "delivered"
                say("交付报告写好，结束")
        # questions: asked mid-session, answered later
        for x in T.values():
            if x.asks_at is not None and t == x.asks_at and x.status == "in_progress":
                x.status, x.busy_until = "escalated", None
                say(f"{x.name} 提问等人（与它无关的部分继续）")
            if x.status == "escalated" and x.answered_at is not None and t >= x.answered_at:
                x.status, x.asks_at = "in_progress", None
                x.busy_until = None
                say(f"人回答了，{x.name} 继续")
        # system actions
        for x in T.values():
            if x.status in ("developed", "accepted"):
                x.status = "merged"
                say(f"{x.name} 合进需求分支")
        if integ["status"] == "absent" and all(x.status == "merged" for x in T.values()):
            integ["status"] = "in_review"
            say("全部合进，系统建集成任务")
        if integ["status"] == "accepted":
            integ["status"] = "merged"
            say("集成任务合并到主分支")
        # start agent sessions within the cap, in plan order
        for x in T.values():
            if running() >= cap:
                break
            if x.busy_until is not None:
                continue
            if x.status == "todo" and all(T[d].status == "merged" for d in x.deps):
                x.status = "in_progress"
                say(f"{x.name} 开工")
            if x.status == "in_progress":
                x.busy_until = t + (x.minutes if x.asks_at is None or t < x.asks_at else x.minutes - 10)
            elif x.status == "in_review":
                x.busy_until = t + 4
            elif x.status == "rework":
                x.busy_until = t + 3
        if integ["until"] is None and running() < cap:
            if integ["status"] == "in_review":
                integ["until"] = t + 5
            elif integ["status"] == "rework":
                integ["until"] = t + 6
            elif integ["status"] == "merged":
                integ["status"], integ["until"] = "report", t + 2
        if integ["status"] == "delivered":
            break
        if running() == 0 and waiting():
            exit_waits.append(t)
            # the loop would exit 3 here; the person answers later and the loop is run again
            say(f"没有能做的事、有事在等人：退出码 3（人在第 {min(x.answered_at for x in waiting())} 分钟回答后重新运行）")
            t = min(x.answered_at for x in waiting())
            continue
        t += 1
    if trace:
        print("S the loop on the 5.8 graph, cap 3 (minute, what happened):")
        print("\n".join(events))
    return t, exit_waits


def serial_minutes() -> int:
    """The same work one session at a time: every agent session back to back, waiting on the person too."""
    develop = 10 + 4 + 3 + 4 + 20 + 25 + 15 + 10   # T-1 with its review round, then the others
    integration = 5 + 6 + 5 + 2
    waiting = 60 - 25  # the question stops everything in v0.1
    return develop + integration + waiting


if __name__ == "__main__":
    p()
    print()
    total, exits = simulate()
    print(f"  no question: cap 3 {simulate(trace=False, ask=False)[0]} min, cap 1 {simulate(cap=1, trace=False, ask=False)[0]} min")
    print(f"\n  cap 3: {total} min; exit 3 at minutes {exits or 'never'}; "
          f"cap 1: {simulate(cap=1, trace=False)[0]} min; one requirement per task by hand (v0.1): ~{serial_minutes()} min "
          f"+ a person splitting and submitting five requirements")
