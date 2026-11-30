#!/bin/sh
# Spike of the one-line FreeHands installer (v0.2, direction 4): check agy, dsh and codex first, install the
# missing ones, then FreeHands itself, then walk through the sign-ins.
#
# This spike only LOOKS. It never downloads, installs or signs in: every step prints what the real installer
# would run. It is meant to be read alongside docs/v0.2-directions.md (direction 4).
#
#     sh spike/v02/install.sh [--record FILE] [--source SPEC]
#
#   --record FILE   write what was found (absolute paths, versions) to FILE, the record FreeHands would read
#                   at start instead of looking the commands up on PATH
#   --source SPEC   where FreeHands itself comes from (default: a placeholder; FreeHands is not on PyPI yet)
#
# Environment for simulating other machines: PATH and HOME as usual.

set -u

RECORD=""
SOURCE="<freehands package or git URL>"
while [ $# -gt 0 ]; do
  case "$1" in
    --record) RECORD=$2; shift 2 ;;
    --source) SOURCE=$2; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

# The versions the adapters were verified on (design 8.1, 9.x).
VERIFIED_agy=1.5.18
VERIFIED_dsh=0.2.2-rc.5
VERIFIED_codex=0.172.0
DSH_APP="/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
would() { printf '   would run: %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

version_of() {  # first x.y.z[-tag] in a command's --version output
  "$1" --version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?' | head -n 1
}

ver_ge() {  # ver_ge 26.8.2 22.19 -> true when the first is at least the second (major.minor)
  a_major=${1%%.*}; a_rest=${1#*.}; a_minor=${a_rest%%.*}
  b_major=${2%%.*}; b_minor=${2#*.}
  [ "$a_major" -gt "$b_major" ] || { [ "$a_major" -eq "$b_major" ] && [ "$a_minor" -ge "$b_minor" ]; }
}

# Where a harness is, as an absolute path: PATH first, then the places its installers put it.
locate() {
  case "$1" in
    agy)   candidates="$HOME/.local/bin/agy /opt/homebrew/bin/agy /usr/local/bin/agy" ;;
    codex) candidates="$HOME/.local/bin/codex /opt/homebrew/bin/codex /usr/local/bin/codex" ;;
    dsh)   candidates="$DSH_APP" ;;  # the desktop app's bundled CLI first: that is what adapters/dsh.py runs
  esac
  if [ "$1" = dsh ] && [ -x "$DSH_APP" ]; then printf '%s\n' "$DSH_APP"; return 0; fi
  p=$(command -v "$1" 2>/dev/null) && [ -n "$p" ] && { printf '%s\n' "$p"; return 0; }
  for c in $candidates; do [ -x "$c" ] && { printf '%s\n' "$c"; return 0; }; done
  return 1
}

# ---------------------------------------------------------------------------------------------------
step "This machine"
OS=$(uname -s)
say "   system: $OS $(uname -m)"
if [ "$OS" != Darwin ]; then
  say "   only macOS is covered by this spike; Linux and Windows routes are not written yet"
fi
BREW=$(command -v brew 2>/dev/null || true)
CURL=$(command -v curl 2>/dev/null || true)
NPM=$(command -v npm 2>/dev/null || true)
NODE_V=""; have node && NODE_V=$(node --version 2>/dev/null | tr -d v)
UV=$(command -v uv 2>/dev/null || true)
PIPX=$(command -v pipx 2>/dev/null || true)
PY=""; for p in python3.14 python3.13 python3.12 python3; do have "$p" && { PY=$(command -v "$p"); break; }; done
PY_V=""; [ -n "$PY" ] && PY_V=$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)
say "   brew: ${BREW:-none}   curl: ${CURL:-none}   npm: ${NPM:-none} (node ${NODE_V:-none})"
say "   uv: ${UV:-none}   pipx: ${PIPX:-none}   python: ${PY:-none} ${PY_V}"
if [ -r /dev/tty ] && (: < /dev/tty) 2>/dev/null; then
  TTY=yes; say "   terminal: yes (questions are read from /dev/tty, so 'curl ... | sh' can still ask)"
else
  TTY=no; say "   terminal: none (the real installer would print this plan and stop, unless run with --yes)"
fi

# ---------------------------------------------------------------------------------------------------
step "Harnesses"
MISSING=""
FOUND_agy=""; FOUND_dsh=""; FOUND_codex=""
for h in agy dsh codex; do
  if path=$(locate "$h"); then
    v=$(version_of "$path"); eval "verified=\$VERIFIED_$h"
    note=""; [ -n "$v" ] && [ "$v" != "$verified" ] && note="  (adapters verified $verified)"
    onpath=$(command -v "$h" 2>/dev/null || true)
    where="on PATH"; [ "$onpath" != "$path" ] && where="NOT on PATH: FreeHands must use the absolute path"
    say "   $h: found $path, version ${v:-unknown}$note, $where"
    eval "FOUND_$h=\"\$path\""
  else
    say "   $h: missing"
    MISSING="$MISSING $h"
  fi
done

# ---------------------------------------------------------------------------------------------------
# Routes. Preference: brew (no sudo, upgrades with everything else) > the vendor's own script > npm.
# Never `brew install dsh`: Homebrew has an unrelated formula with that name; DeepSeek Harness is the cask.
plan_for() {
  case "$1" in
    agy)
      if [ -n "$BREW" ]; then echo "brew install --cask antigravity-cli"
      elif [ -n "$CURL" ]; then echo "curl -fsSL https://antigravity.google/cli/install.sh | bash"
      else echo "MANUAL: needs brew or curl"; fi ;;
    dsh)
      if [ -n "$BREW" ]; then echo "brew install --cask deepseek-harness"
      elif [ -n "$NPM" ] && [ -n "$NODE_V" ] && ver_ge "$NODE_V" 22.19; then echo "npm install -g @deepseek-ai/dsh"
      elif [ -n "$NPM" ]; then echo "MANUAL: npm route needs Node 22.19 or later (have ${NODE_V:-none})"
      else echo "MANUAL: install the DeepSeek Harness desktop app"; fi ;;
    codex)
      if [ -n "$BREW" ]; then echo "brew install --cask codex"
      elif [ -n "$NPM" ]; then echo "npm install -g @openai/codex"
      else echo "MANUAL: needs brew or npm (or Codex's standalone installer)"; fi ;;
  esac
}

step "Install the missing harnesses"
if [ -z "$MISSING" ]; then
  say "   nothing to install"
else
  say "   the real installer asks once: 'Install${MISSING}? [Y/n]'  (one answer for all, no sudo)"
  for h in $MISSING; do
    cmd=$(plan_for "$h")
    case "$cmd" in
      MANUAL:*) say "   $h: cannot install by itself -> ${cmd#MANUAL: }" ;;
      *) say "   $h:"; would "$cmd"; say "   then: check again, and stop with the command's own output if it failed" ;;
    esac
  done
fi

# ---------------------------------------------------------------------------------------------------
step "Install FreeHands"
if [ -n "$PY_V" ] && ver_ge "$PY_V" 3.12; then pyok=yes; else pyok=no; fi
if [ -n "$UV" ]; then
  would "uv tool install $SOURCE   (uv brings its own Python 3.12 if this machine has none)"
elif [ -n "$PIPX" ] && [ "$pyok" = yes ]; then
  would "pipx install $SOURCE"
elif [ -n "$BREW" ]; then
  would "brew install uv && uv tool install $SOURCE"
elif [ -n "$CURL" ]; then
  would "curl -LsSf https://astral.sh/uv/install.sh | sh && uv tool install $SOURCE"
else
  say "   cannot install FreeHands: needs uv, pipx with Python 3.12+, brew or curl"
fi

# ---------------------------------------------------------------------------------------------------
step "Record what was found"
say "   the record FreeHands would read at start, so a desktop launch with a short PATH still finds them:"
rec="{\"agy\": \"${FOUND_agy}\", \"dsh\": \"${FOUND_dsh}\", \"codex\": \"${FOUND_codex}\"}"
say "   $rec" | sed "s#$HOME#~#g"
if [ -n "$RECORD" ]; then printf '%s\n' "$rec" > "$RECORD"; say "   written to $RECORD"; fi

# ---------------------------------------------------------------------------------------------------
step "Sign in (cannot be done for you)"
if [ -n "$FOUND_codex" ]; then
  if "$FOUND_codex" login status >/dev/null 2>&1; then say "   codex: signed in"
  else say "   codex: not signed in -> run: codex login  (opens the browser)"; fi
else
  say "   codex: after installing, run: codex login  (opens the browser)"
fi
say "   agy: no local way to tell; first run of 'agy' signs in with a Google account in the browser"
say "   dsh: no local way to tell; set the DeepSeek API key in 'dsh web' settings"

# ---------------------------------------------------------------------------------------------------
step "Last: the same check FreeHands runs at every start"
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -n "$PY" ] && [ -f "$here/doctor.py" ]; then
  would "freehands doctor   (here: python3 spike/v02/doctor.py)"
else
  would "freehands doctor"
fi
say ""
