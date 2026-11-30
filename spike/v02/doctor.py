"""Spike for the startup check (v0.2): are agy, dsh and codex on this machine, and can FreeHands start them?

No model, no network, nothing installed. It only looks: PATH lookups, the places the installers put the
binaries, `--version`, Codex's local `codex login status`, and the tools an install route needs (curl, npm
and its Node version, brew). For a harness that is missing it prints the install command it would offer,
without running it.

    python3 spike/v02/doctor.py [--path PATH] [--home DIR] [--json OUT]

--path replaces PATH for the lookup (e.g. the PATH a process started from launchd or a desktop shortcut
gets), --home replaces HOME (an empty directory makes every harness look missing). The result is printed
and, with --json, written as JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import time

# What FreeHands runs (freehands/adapters): codex and agy by bare name, so PATH decides; dsh through
# adapters.dsh.binary(): $FREEHANDS_DSH, then the desktop app's bundled CLI, then PATH.
DSH_APP = "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"

HARNESSES = {
    "agy": {
        "role": "planner",
        "launch": "agy acp (looked up on PATH)",
        "verified": "1.5.18",
        "places": ["~/.local/bin/agy"],
        "login": None,  # no local status command; ~/.gemini/antigravity-cli holds its state
        "routes": [
            {"via": "script", "needs": ["curl", "bash"], "command": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
             "puts": "~/.local/bin/agy"},
            {"via": "brew", "needs": ["brew"], "command": "brew install --cask antigravity-cli"},
        ],
        "after": "agy (first run signs in with a Google account in the browser)",
    },
    "dsh": {
        "role": "implementer",
        "launch": "$FREEHANDS_DSH, else the DeepSeek Harness app's bundled CLI, else dsh on PATH",
        "verified": "0.2.2-rc.5",
        "places": [DSH_APP, "~/.local/bin/dsh"],
        "login": None,  # credentials live under ~/.dsh; no status command found
        "routes": [
            {"via": "npm", "needs": ["npm", "node>=22.19"], "command": "npm install -g @deepseek-ai/dsh"},
            {"via": "app", "needs": [], "command": None, "manual": "install the DeepSeek Harness desktop app; FreeHands finds its bundled CLI"},
        ],
        "after": "dsh web (set the DeepSeek API key in its settings)",
    },
    "codex": {
        "role": "reviewer",
        "launch": "codex exec (looked up on PATH)",
        "verified": "0.172.0",
        "places": ["~/.local/bin/codex", "/opt/homebrew/bin/codex"],
        "login": ["codex", "login", "status"],
        "routes": [
            {"via": "npm", "needs": ["npm"], "command": "npm install -g @openai/codex"},
            {"via": "brew", "needs": ["brew"], "command": "brew install --cask codex"},
        ],
        "after": "codex login (opens the browser to sign in with ChatGPT)",
    },
}


def run(cmd: list[str], env: dict, timeout: float = 10) -> tuple[int | None, str, float]:
    started = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout + p.stderr).strip(), round(time.time() - started, 3)
    except FileNotFoundError:
        return None, "not found", round(time.time() - started, 3)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout}s", round(time.time() - started, 3)


def version_of(text: str) -> str | None:
    m = re.search(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", text)
    return m.group(0) if m else None


def tools(env: dict) -> dict:
    out = {name: shutil.which(name, path=env["PATH"]) for name in ("curl", "bash", "npm", "node", "brew")}
    node = None
    if out["node"]:
        code, text, _ = run([out["node"], "--version"], env)
        node = version_of(text) if code == 0 else None
    out["node_version"] = node
    return out


def node_ok(version: str | None, need: str) -> bool:
    if not version:
        return False
    have = tuple(int(x) for x in version.split("-")[0].split("."))
    major, minor = (int(x) for x in need.split(">=")[1].split("."))
    return have >= (major, minor, 0)


def check(name: str, spec: dict, env: dict, have: dict) -> dict:
    home = env["HOME"]
    on_path = shutil.which(name, path=env["PATH"])
    elsewhere = [p for p in (os.path.expanduser(x.replace("~", home, 1)) if x.startswith("~") else x for x in spec["places"])
                 if os.path.exists(p) and p != on_path]
    # What FreeHands would actually start today.
    if name == "dsh":
        launchable = env.get("FREEHANDS_DSH") or (DSH_APP if os.path.exists(DSH_APP) else None) or on_path
    else:
        launchable = on_path
    found = launchable or (elsewhere[0] if elsewhere else None)
    r = {"harness": name, "role": spec["role"], "freehands_starts": spec["launch"], "on_path": on_path,
         "found_elsewhere": elsewhere, "launchable": bool(launchable)}
    if found:
        code, text, secs = run([found, "--version"], env)
        r["version"] = version_of(text) if code == 0 else None
        r["version_seconds"] = secs
        r["verified_version"] = spec["verified"]
        r["drift"] = bool(r["version"]) and r["version"] != spec["verified"]
        if spec["login"] and launchable:
            code, text, secs = run([launchable, *spec["login"][1:]], env)
            r["login"] = {"ok": code == 0, "says": text.splitlines()[0] if text else "", "seconds": secs}
        else:
            r["login"] = None if not found else "unknown: no local status command, needs a real session (freehands.probe)"
    if not launchable:
        r["state"] = "installed, but FreeHands cannot start it (not on PATH)" if found else "missing"
        if found:
            r["fix"] = f"add {os.path.dirname(found)} to PATH for FreeHands, or remember the absolute path"
        else:
            offers = []
            for route in spec["routes"]:
                missing = [n for n in route["needs"]
                           if not (node_ok(have["node_version"], n.split("node")[1]) if n.startswith("node>=") else have.get(n))]
                offers.append({**route, "usable": not missing, "missing": missing})
            r["offers"] = offers
            r["after_install"] = spec["after"]
    else:
        r["state"] = "ok" if r.get("login") is None or not isinstance(r["login"], dict) or r["login"]["ok"] else "not signed in"
    return r


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--path")
    a.add_argument("--home")
    a.add_argument("--json")
    args = a.parse_args()
    env = dict(os.environ)
    if args.path is not None:
        env["PATH"] = args.path
    if args.home:
        env["HOME"] = args.home
    started = time.time()
    have = tools(env)
    results = [check(n, s, env, have) for n, s in HARNESSES.items()]
    report = {"path": env["PATH"] if args.path is not None else "(this shell's PATH, not recorded)", "home_overridden": bool(args.home), "tools": have, "harnesses": results,
              "seconds": round(time.time() - started, 3)}
    text = json.dumps(report, ensure_ascii=False, indent=1).replace(os.path.expanduser("~"), "~")
    print(text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()
