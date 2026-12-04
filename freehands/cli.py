"""The command line: the only way a person's words get into the store, exactly as typed.

    freehands init [--repo PATH] [--planner SPEC] [--implementer SPEC] [--reviewer SPEC] [--researcher SPEC]
    freehands submit TEXT | --file PATH [--research]
                                                 a new requirement; --research: look for existing open-source
                                                 projects to borrow from before the plan (searches the web)
    freehands talk R-1                           show the conversation so far, and whose turn it is
    freehands say R-1 TEXT | --file PATH         your turn in the conversation, before you approve the plan: an
                                                 answer to the planner, something to add, or, with a plan shown,
                                                 what you do not agree with (the planner then plans again)
    freehands start R-1                          "stop asking, plan with what you have"; you still approve the plan
    freehands plan R-1                           show the plan waiting for approval
    freehands approve R-1                        approve the plan as it is shown
    freehands answer Q-1 CHOICE [--note TEXT] [--check TEXT]
                                                 answer a question asked while the work is under way
    freehands accept R-1 [--note TEXT]           accept what was delivered
    freehands rework R-1 --note WHAT-IS-WRONG    send a delivery back, in your own words
    freehands reply R-1 --note WORDS             answer a delivery in your own words; the planner judges
                                                 whether they accept it or ask for changes
    freehands run [R-1] [--wait]                 drive the work until it is done or waits for a person; --wait
                                                 sleeps through an account's usage limit instead of exiting
    freehands status [R-1]
    freehands log [R-1]                          every action taken on the store
    freehands config KEY VALUE                   e.g. harness.reviewer codex, model.reviewer gpt-6.1-terra,
                                                 effort.reviewer medium (the harness's own names; model for Codex and
                                                 ACP agents, effort for Codex), parallel 3 (sessions at once, over all
                                                 requirements), stall 1800 (seconds with no sign of life
                                                 = stuck), churn 3600 (seconds of talk with no progress = spinning),
                                                 gate on (requirements on the same files wait for each other
                                                 instead of resolving conflicts when they merge; default off),
                                                 acceptance.auto_accept_s 86400 (accept a delivery nobody
                                                 answered for this long; default never),
                                                 research.timeout 300 (seconds a research session may take),
                                                 resume off (each round of the conversation starts a new planner
                                                 session that reads the store, instead of loading the last one)
    freehands [tui]                              the same in the terminal, on the repository you are in
                                                 (needs Node 22.19 or newer)

The home directory (store, worktrees, raw harness logs) is --home, or $FREEHANDS_HOME, or
./.freehands; `freehands tui` without either opens the git repository you are in, with its home in
<repository>/.freehands. Exit code 3 from `run` means a person is needed; 5 means what is left only waits
for an account's usage limit to come back (run again then, or use --wait).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

from . import adapters, gitops
from .home import InitError, init_home
from .scheduler import Scheduler, open_home, plan_lines, report
from .store import RuleError, Store

HUMAN = ("human", "human")
ROLES = ("planner", "implementer", "reviewer", "researcher")


def cmd_init(args) -> int:
    try:
        _, repo, main = init_home(args.home, args.repo, args.main,
                                  {role: getattr(args, role) for role in ROLES})
    except InitError as problem:
        print(problem)
        return 1
    print(f"FreeHands home at {os.path.abspath(args.home)}; repository {repo}; work merges into `{main}`")
    return 0


def cmd_submit(args) -> int:
    store, _ = open_home(args.home)
    if args.file and args.text:
        print("give the requirement either as text or as --file, not both", file=sys.stderr)
        return 2
    text = open(args.file, encoding="utf-8").read() if args.file else args.text
    result = store.act(*HUMAN, "submit_requirement", text=text or "", research=bool(args.research))
    first = "look for existing projects and draft a plan" if args.research else "draft a plan"
    print(f"{result['requirement_id']} submitted. Run `freehands run`: the planner asks what it needs to know, "
          f"then will {first}.")
    return 0


def cmd_plan(args) -> int:
    store, _ = open_home(args.home)
    req = store.requirement(args.requirement)
    print(f"{req['id']} `{req['status']}`\n{req['text']}\n")
    for line in plan_lines(store, args.requirement):
        print(line)
    return 0


def cmd_approve(args) -> int:
    store, _ = open_home(args.home)
    store.act(*HUMAN, "approve_plan", requirement_id=args.requirement)
    print(f"{args.requirement} approved")
    return 0


WHO = {"person": "you", "planner": "FreeHands", "system": "FreeHands"}


def cmd_talk(args) -> int:
    store, _ = open_home(args.home)
    req = store.requirement(args.requirement)
    print(f"{req['id']} `{req['status']}`\nyou: {req['text']}")
    for e in store.conversation(args.requirement):
        if e["kind"] == "start":
            print("you: (start: plan with what you have)")
        elif e["kind"] == "answer":
            print(f"you: {e['choice']}" + (f" — {e['text']}" if e["text"] else ""))
        else:
            print(f"{WHO[e['who']]}: {e['text']}")
            for i, option in enumerate(e.get("options") or []):
                print(f"    [{i}] {option}")
    turn = {"talking": f"your turn: freehands say {req['id']} TEXT, or freehands start {req['id']}",
            "draft": "the planner's turn: freehands run",
            "awaiting_approval": f"the plan waits for you: freehands plan {req['id']}, then freehands approve "
                                 f"{req['id']}, or freehands say {req['id']} TEXT"}.get(req["status"])
    if turn:
        print(f"\n{turn}")
    return 0


def cmd_say(args) -> int:
    store, _ = open_home(args.home)
    if args.file and args.text:
        print("give your words either as text or as --file, not both", file=sys.stderr)
        return 2
    text = open(args.file, encoding="utf-8").read() if args.file else args.text
    result = store.act(*HUMAN, "say", requirement_id=args.requirement, text=text or "")
    print(f"stored as you typed it" + ("; the plan that was shown is set aside, the planner plans again"
                                       if result["voided"] else "")
          + ("; FreeHands is still reading the existing code, and answers you once that is done"
             if result.get("scanning") else "") + ". Run `freehands run` for the planner's turn.")
    return 0


def cmd_start(args) -> int:
    store, _ = open_home(args.home)
    store.act(*HUMAN, "start", requirement_id=args.requirement)
    print(f"{args.requirement}: the planner stops asking and plans with what it has; you approve the plan when it "
          "is there. Run `freehands run`.")
    return 0


def cmd_answer(args) -> int:
    store, _ = open_home(args.home)
    if len(args.note or []) > 1 or len(args.check or []) > 1:
        print("give --note and --check at most once each", file=sys.stderr)
        return 2
    result = store.act(*HUMAN, "answer_decision", decision_id=args.decision, choice=args.choice,
                       note=(args.note or [""])[0], new_check=(args.check or [""])[0])
    print("answer stored:", json.dumps(result, ensure_ascii=False))
    return 0


def cmd_accept(args) -> int:
    store, _ = open_home(args.home)
    store.act(*HUMAN, "accept_delivery", requirement_id=args.requirement, note=args.note or "")
    print(f"{args.requirement} accepted")
    return 0


def cmd_rework(args) -> int:
    store, _ = open_home(args.home)
    store.act(*HUMAN, "send_back", requirement_id=args.requirement, text=args.note)
    print(f"{args.requirement} sent back; run `freehands run` to have it reworked")
    return 0


def cmd_reply(args) -> int:
    store, _ = open_home(args.home)
    store.act(*HUMAN, "reply_delivery", requirement_id=args.requirement, text=args.note)
    print(f"{args.requirement}: your words go to the planner; run `freehands run` to have them taken in")
    return 0


def cmd_run(args) -> int:
    if os.environ.get("FREEHANDS_OWN_GROUP"):
        os.setpgrp()  # so a test can kill the scheduler by its group (each harness has a group of its own)
    # SIGTERM takes the same way out as Ctrl-C, so the running harness is killed, not orphaned. While
    # git is writing the user's own checkout, both wait until it is done instead of killing it half way.
    def stop(signum, _frame):
        code = 143 if signum == signal.SIGTERM else 130
        if gitops.CRITICAL["depth"]:
            gitops.CRITICAL["deferred"] = code
            return
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        sys.exit(code)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    store, paths = open_home(args.home)
    print(f"scheduler process {os.getpid()} started", flush=True)
    code = Scheduler(store, paths).run(args.requirement, args.max_steps, wait=args.wait)
    print("\n=== status ===")
    for line in report(store, args.requirement):
        print(line)
    return code


def cmd_status(args) -> int:
    store, _ = open_home(args.home)
    for line in report(store, args.requirement):
        print(line)
    for p in store.pauses():
        print(f"\n{p['harness']} is paused by its account's usage limit "
              + (f"until {time.strftime('%Y-%m-%d %H:%M', time.localtime(p['until']))}" if p["until"] else
                 f"until a person answers {p['decision_id'] or '(a question asked when work needs it)'}"))
    for req in store.requirements():
        if args.requirement and req["id"] != args.requirement:
            continue
        scanning = store.scanning(req["id"])
        if scanning and scanning["said_since"]:  # design 5.14: their words wait while the scan ends
            print(f"\n{req['id']}: what you said is stored. FreeHands is still reading the existing code, and "
                  "answers you once that is done: freehands run")
        if req["status"] == "talking":
            print(f"\n{req['id']}: the planner asked you something: freehands talk {req['id']}, then freehands say "
                  f"{req['id']} TEXT, or freehands start {req['id']}")
        if req["status"] == "awaiting_acceptance":
            backs = len(store.feedback(req["id"]))
            print(f"\n{req['id']} is delivered and waits for you" + (f" (sent back {backs} times so far)" if backs else "")
                  + f": freehands accept {req['id']}, or freehands rework {req['id']} --note WHAT-IS-WRONG")
        open_now = [dict(d, options=json.loads(d["options"])) for d in store.decisions(req["id"])
                    if d["status"] == "open" and not d.get("kind")]  # several parts of a plan may ask at once
        for d in [*open_now, *store.open_account_decisions(req["id"])]:
            if not d:
                continue
            print(f"\n{d['id']} waits for an answer: {d['question']}")
            for i, option in enumerate(d["options"]):
                print(f"  [{i}] {option}")
            if d.get("detail"):
                print("  detail:\n    " + d["detail"].replace("\n", "\n    "))
    return 0


def cmd_log(args) -> int:
    store, _ = open_home(args.home)
    for e in store.events():
        detail = json.loads(e["detail"])
        if e["action"] in ("get_task", "get_requirement", "set_session_process", "revoke_sessions"):
            continue
        shown = {k: v for k, v in detail.get("args", {}).items() if k not in ("token", "final_text")}
        if args.requirement and args.requirement not in json.dumps(detail, ensure_ascii=False):
            continue
        line = f"{e['n']:>4} {e['actor']:<10} {e['action']:<18} {'ok     ' if e['ok'] else 'REFUSED'} "
        line += json.dumps(shown, ensure_ascii=False)[:160]
        if not e["ok"]:
            line += f"\n       -> {detail.get('refused', '')[:200]}"
        print(line)
    return 0


TUI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tui", "freehands-tui.mjs")
NODE_MIN = (22, 19)


def cmd_tui(args) -> int:
    """The terminal page. It is a Node program (tui/), built into one file shipped with the package; it starts
    `freehands gateway` and talks to it over pipes."""
    from . import projects
    if args.home_given or os.environ.get("FREEHANDS_HOME"):
        home = os.path.abspath(args.home)
        if not os.path.exists(os.path.join(home, "freehands.db")):
            print(f"no FreeHands home at {home}; run `freehands init` first", file=sys.stderr)
            return 1
    else:
        try:  # the repository you are in becomes a project, the way an editor opens a folder
            home = projects.open_folder(args.path or os.getcwd())["home"]
        except projects.FolderError as problem:
            print(problem, file=sys.stderr)
            return 1
    node = shutil.which("node")
    if not node:
        print("the terminal page needs Node.js 22.19 or newer: https://nodejs.org", file=sys.stderr)
        return 1
    version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    m = re.match(r"v(\d+)\.(\d+)", version)
    if not m or (int(m.group(1)), int(m.group(2))) < NODE_MIN:
        print(f"the terminal page needs Node.js 22.19 or newer; this is {version or 'unknown'}", file=sys.stderr)
        return 1
    if not os.path.exists(TUI):
        print(f"the terminal page is missing ({TUI}); build it with `npm run build` in tui/", file=sys.stderr)
        return 1
    env = dict(os.environ, FREEHANDS_PYTHON=sys.executable, FREEHANDS_HOME=home)
    # The gateway is `python -m freehands`: make this copy of the package importable, installed or not.
    package_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env["PYTHONPATH"] = os.pathsep.join(p for p in (package_root, os.environ.get("PYTHONPATH")) if p)
    return subprocess.call([node, TUI], env=env)


def cmd_gateway(args) -> int:
    from .gateway import serve
    return serve(os.path.abspath(args.home), autorun=not args.no_run)


def cmd_config(args) -> int:
    store, _ = open_home(args.home)
    store.set_config(args.key, args.value)
    print(f"{args.key} = {args.value}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="freehands", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", default=None)
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("init")
    s.add_argument("--repo")
    s.add_argument("--main", help="the branch work is merged into (default: the repository's current branch)")
    for role in ROLES:
        s.add_argument(f"--{role}", help=f"harness for the {role} (default {adapters.DEFAULTS[role]})")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("submit")
    s.add_argument("text", nargs="?")
    s.add_argument("--file")
    s.add_argument("--research", action="store_true",
                   help="before the plan, look on the web for existing projects to borrow from")
    s.set_defaults(func=cmd_submit)

    s = sub.add_parser("plan")
    s.add_argument("requirement")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("approve", help="approve the plan as it is shown")
    s.add_argument("requirement")
    s.set_defaults(func=cmd_approve)

    s = sub.add_parser("talk", help="show the conversation so far")
    s.add_argument("requirement")
    s.set_defaults(func=cmd_talk)

    s = sub.add_parser("say", help="your turn in the conversation, before you approve the plan")
    s.add_argument("requirement")
    s.add_argument("text", nargs="?")
    s.add_argument("--file")
    s.set_defaults(func=cmd_say)

    s = sub.add_parser("start", help="stop the questions: plan with what you have")
    s.add_argument("requirement")
    s.set_defaults(func=cmd_start)

    s = sub.add_parser("answer")
    s.add_argument("decision")
    s.add_argument("choice", type=int)
    s.add_argument("--note", action="append")
    s.add_argument("--check", action="append")
    s.set_defaults(func=cmd_answer)

    s = sub.add_parser("accept", help="accept what was delivered")
    s.add_argument("requirement")
    s.add_argument("--note")
    s.set_defaults(func=cmd_accept)

    s = sub.add_parser("rework", help="send a delivery back, saying what is wrong")
    s.add_argument("requirement")
    s.add_argument("--note", required=True)
    s.set_defaults(func=cmd_rework)

    s = sub.add_parser("run")
    s.add_argument("requirement", nargs="?")
    s.add_argument("--max-steps", type=int, default=60)
    s.add_argument("--wait", action="store_true",
                   help="when only an account's usage limit is left to wait for, sleep until it comes back and go on")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("status")
    s.add_argument("requirement", nargs="?")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("log")
    s.add_argument("requirement", nargs="?")
    s.set_defaults(func=cmd_log)

    s = sub.add_parser("reply", help="answer a delivery in your own words; the planner judges them")
    s.add_argument("requirement")
    s.add_argument("--note", required=True)
    s.set_defaults(func=cmd_reply)

    s = sub.add_parser("tui", help="the terminal page, on the repository you are in")
    s.add_argument("path", nargs="?", help="the repository to open (default: the current directory)")
    s.set_defaults(func=cmd_tui)

    s = sub.add_parser("gateway")  # started by the terminal page, not by a person
    s.add_argument("--no-run", action="store_true")
    s.set_defaults(func=cmd_gateway)

    s = sub.add_parser("config")
    s.add_argument("key")
    s.add_argument("value")
    s.set_defaults(func=cmd_config)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command is None:  # plain `freehands`: the terminal page
        args = parser().parse_args([*(argv if argv is not None else sys.argv[1:]), "tui"])
    args.home_given = args.home is not None
    if args.home is None:
        args.home = os.environ.get("FREEHANDS_HOME", ".freehands")
    try:
        return args.func(args)
    except RuleError as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 2
    except gitops.GitError as failure:
        print(f"git: {failure}" + (f"\n{failure.detail}" if failure.detail else ""), file=sys.stderr)
        return 1
    except OSError as failure:
        print(f"{type(failure).__name__}: {failure}", file=sys.stderr)
        return 1
