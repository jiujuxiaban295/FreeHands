#!/usr/bin/env bash
# FreeHands 一键安装。
#
#     curl -fsSL https://raw.githubusercontent.com/jiujuxiaban295/FreeHands/main/install.sh | bash
#
# 先查这台机器上 FreeHands 要用的东西：git、Node（终端界面）、uv（装 FreeHands 本身），以及三个编码 agent：
# agy（规划）、dsh（实现）、codex（验收）。缺哪个就说用哪条命令装、问你要不要装，按 y 才装。最后装 FreeHands，
# 并告诉你三个 agent 各自怎么登录。不用 sudo；Homebrew 自己的安装程序会问你的密码，那是它的事。
#
# 选项（用管道运行时写在 `bash -s --` 后面，例如 `curl -fsSL … | bash -s -- --yes`）：
#   --yes        不问，缺的全装（没有终端时必须加，否则只打印计划）
#   --dry-run    只看不装：每一步只打印会运行的命令
#   --ref REF    装 FreeHands 的哪个分支或标签（默认 main；也可以用环境变量 FREEHANDS_REF）
#
# 环境变量：FREEHANDS_SOURCE 整个替换 FreeHands 的来源（比如本地目录，测试用）。
# 设计见 docs/v0.2-directions.md 方向四。

set -u

REPO_URL="https://github.com/jiujuxiaban295/FreeHands"
REF="${FREEHANDS_REF:-main}"
YES=no
DRY=no
while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=yes; shift ;;
    --dry-run) DRY=yes; shift ;;
    --ref) REF="${2:?--ref 后面要写分支或标签}"; shift 2 ;;
    -h|--help) sed -n '2,17p' "$0" 2>/dev/null || true; exit 0 ;;
    *) echo "不认识的选项：$1" >&2; exit 2 ;;
  esac
done
SOURCE="${FREEHANDS_SOURCE:-git+${REPO_URL}@${REF}}"

# FreeHands 的适配器验证过的版本（设计 8.1、9.x）。不一样时只提示，不拦（方向四 D4）。
VERIFIED_agy=1.5.18
VERIFIED_dsh=0.2.2-rc.5
VERIFIED_codex=0.172.0
NODE_NEED=22.19        # 终端界面
NODE_NEED_DSH=24.9     # npm 上的 @deepseek-ai/dsh
DSH_APP="/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"

# --- 输出 -------------------------------------------------------------------------------------------
if [ -t 1 ]; then B=$'\033[1m'; G=$'\033[32m'; Y=$'\033[33m'; R=$'\033[31m'; D=$'\033[2m'; N=$'\033[0m'
else B=""; G=""; Y=""; R=""; D=""; N=""; fi
say()  { printf '%s\n' "$*"; }
step() { printf '\n%s== %s%s\n' "$B" "$*" "$N"; }
ok()   { printf '   %s✓%s %s\n' "$G" "$N" "$*"; }
warn() { printf '   %s!%s %s\n' "$Y" "$N" "$*"; }
bad()  { printf '   %s✗%s %s\n' "$R" "$N" "$*"; }
note() { printf '   %s%s%s\n' "$D" "$*" "$N"; }
have() { command -v "$1" >/dev/null 2>&1; }

# 用 `curl … | bash` 运行时，标准输入是管道，只能从 /dev/tty 读你的回答。
if (exec </dev/tty) 2>/dev/null; then TTY=yes; else TTY=no; fi

ask() {  # ask "问题" -> 0 表示要装
  if [ "$YES" = yes ]; then say "   $1 [y/N] y（--yes）"; return 0; fi
  if [ "$DRY" = yes ]; then say "   ${D}（会问你）${N}$1"; return 0; fi  # 只看不装：照着"装"走一遍，命令只打印
  if [ "$TTY" = no ]; then return 1; fi
  printf '   %s [y/N] ' "$1" >/dev/tty
  read -r answer </dev/tty || return 1
  case "$answer" in y|Y|yes|YES|是) return 0 ;; *) return 1 ;; esac
}

run() {  # run "命令"：显示后执行；--dry-run 只显示
  say "   ${D}→ $1${N}"
  [ "$DRY" = yes ] && return 0
  bash -c "$1"
}

version_of() {  # 第一个 x.y.z[-tag]
  "$@" --version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?' | head -n 1
}

ver_ge() {  # ver_ge 26.8.2 22.19：前者至少是后者（比主版本和次版本）
  local a_major=${1%%.*} a_rest=${1#*.} b_major=${2%%.*} b_minor=${2#*.}
  local a_minor=${a_rest%%.*}
  [ "$a_major" -gt "$b_major" ] || { [ "$a_major" -eq "$b_major" ] && [ "$a_minor" -ge "$b_minor" ]; }
}

refresh_path() {  # 装完以后，让这个脚本自己也找得到新装的命令
  # _FH_SEARCH_DIRS：只给测试用，模拟一台 /opt/homebrew 里什么都没有的机器
  for d in ${_FH_SEARCH_DIRS-"$HOME/.local/bin" "$HOME/.cargo/bin" /opt/homebrew/bin /usr/local/bin}; do
    case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
  done
  if have npm; then
    local prefix; prefix=$(npm prefix -g 2>/dev/null) && [ -n "$prefix" ] && case ":$PATH:" in *":$prefix/bin:"*) ;; *) PATH="$prefix/bin:$PATH" ;; esac
  fi
  export PATH
  hash -r 2>/dev/null || true
}

locate() {  # 一个 agent 的绝对路径：dsh 先看桌面应用里带的命令行（adapters/dsh.py 也是这个顺序）
  case "$1" in
    dsh)
      if [ -n "${FREEHANDS_DSH:-}" ] && [ -x "$FREEHANDS_DSH" ]; then printf '%s\n' "$FREEHANDS_DSH"; return 0; fi
      if [ -x "$DSH_APP" ]; then printf '%s\n' "$DSH_APP"; return 0; fi ;;
  esac
  command -v "$1" 2>/dev/null
}

FAILED=""
SKIPPED=""

# 装一样东西：说明、问、装、再查一遍。
offer() {  # offer 名字 "说明" "命令" 检查函数
  local name=$1 why=$2 cmd=$3 check=$4
  if ask "装 $name 吗？（${why}）"; then
    if run "$cmd"; then
      refresh_path
      if [ "$DRY" = yes ]; then note "（只看不装）"; return 0; fi
      if $check; then ok "$name 装好了"; return 0; fi
      bad "$name 的安装命令跑完了，但还是找不到它"
    else
      bad "$name 没装成，上面是安装命令自己的输出"
    fi
    FAILED="$FAILED $name"
    return 1
  fi
  SKIPPED="$SKIPPED $name"
  note "跳过 ${name}。以后要装，运行：$cmd"
  return 1
}

# ---------------------------------------------------------------------------------------------------
say "${B}FreeHands 安装${N}  ${D}（${SOURCE}）${N}"
[ "$DRY" = yes ] && warn "--dry-run：只看不装"

step "这台机器"
OS=$(uname -s)
ARCH=$(uname -m)
say "   系统：$OS $ARCH"
case "$OS" in
  Darwin) ;;
  Linux) warn "Linux 上还没有完整测试过：agent 都按 npm 或官方脚本装，DeepSeek Harness 桌面应用不可用" ;;
  *) bad "只支持 macOS 和 Linux"; exit 1 ;;
esac
refresh_path
if [ "$TTY" = no ] && [ "$YES" = no ] && [ "$DRY" = no ]; then
  warn "没有终端，没法问你：下面只打印要做的事，不安装。要直接装，在命令后加 --yes"
  DRY=yes
fi

if have git; then ok "git $(version_of git)"
else
  bad "没有 git：FreeHands 在 git 仓库里干活"
  if [ "$OS" = Darwin ]; then
    offer git "苹果的命令行开发工具，会弹出系统的安装窗口" "xcode-select --install" "have git" || true
  else
    note "用系统的包管理器装 git，比如 sudo apt install git"
  fi
fi
have curl && ok "curl" || warn "没有 curl：有些安装途径用不了"

BREW=""
if have brew; then BREW=$(command -v brew); ok "Homebrew $(version_of brew)"
elif [ "$OS" = Darwin ]; then
  warn "没有 Homebrew。有了它，Node 和三个 agent 都能用一条命令装，以后也能一起更新"
  if offer Homebrew "它的安装程序会问你的开机密码" \
      '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"' "have brew"; then
    BREW=$(command -v brew || echo brew)
  fi
fi

# ---------------------------------------------------------------------------------------------------
step "Node（终端界面要 $NODE_NEED 以上）"
node_ok() { have node && ver_ge "$(version_of node)" "$NODE_NEED"; }
if node_ok; then ok "Node $(version_of node)"
else
  if have node; then warn "Node $(version_of node) 太旧，终端界面要 $NODE_NEED 以上"; else warn "没有 Node"; fi
  if [ -n "$BREW" ]; then
    offer Node "终端界面用它" "brew install node" node_ok || true
  else
    note "没有 Homebrew，没法替你装 Node：去 https://nodejs.org 下载安装，或者用 nvm、fnm"
    FAILED="$FAILED Node"
  fi
fi

step "uv（用来装 FreeHands；没有 Python 3.12 时它自己带一个）"
if have uv; then ok "uv $(version_of uv)"
else
  if [ -n "$BREW" ]; then cmd="brew install uv"; else cmd="curl -LsSf https://astral.sh/uv/install.sh | sh"; fi
  offer uv "装 FreeHands 要用它" "$cmd" "have uv" || true
fi

# ---------------------------------------------------------------------------------------------------
step "三个编码 agent"
report_agent() {  # report_agent 名字 角色
  local name=$1 role=$2 path v verified
  path=$(locate "$name") || return 1
  v=$(version_of "$path"); eval "verified=\$VERIFIED_$name"
  if [ -n "$v" ] && [ "$v" != "$verified" ]; then
    ok "$name ${v}（${role}）  ${D}适配器验证过的是 ${verified}，一般没问题；不放心可以跑接入探测：python3 -m freehands.probe ${name}（会花 token）${N}"
  else
    ok "$name ${v:-版本未知}（${role}）"
  fi
  return 0
}

route_agy() {
  if [ -n "$BREW" ]; then echo "brew install --cask antigravity-cli"
  elif have curl; then echo "curl -fsSL https://antigravity.google/cli/install.sh | bash"; fi
}
route_dsh() {
  # 不要 brew install dsh：Homebrew 里有一个同名、不相干的 formula。DeepSeek Harness 是 cask（桌面应用，带命令行）。
  if [ -n "$BREW" ] && [ "$OS" = Darwin ]; then echo "brew install --cask deepseek-harness"
  elif have npm && ver_ge "$(version_of node)" "$NODE_NEED_DSH"; then echo "npm install -g @deepseek-ai/dsh"; fi
}
route_codex() {
  if [ -n "$BREW" ] && [ "$OS" = Darwin ]; then echo "brew install --cask codex"
  elif have npm; then echo "npm install -g @openai/codex"; fi
}

for pair in "agy:规划者" "dsh:实现者" "codex:验收者"; do
  name=${pair%%:*}; role=${pair#*:}
  report_agent "$name" "$role" && continue
  warn "没有 ${name}（${role}要用）"
  cmd=$(route_$name)
  if [ -z "$cmd" ]; then
    case "$name" in
      dsh) note "装 dsh 要 Homebrew（DeepSeek Harness 桌面应用），或者 Node $NODE_NEED_DSH 以上的 npm" ;;
      codex) note "装 codex 要 Homebrew 或 npm" ;;
      agy) note "装 agy 要 Homebrew 或 curl" ;;
    esac
    FAILED="$FAILED $name"
    continue
  fi
  offer "$name" "FreeHands 的$role" "$cmd" "locate $name" && [ "$DRY" = no ] && report_agent "$name" "$role" >/dev/null || true
done

# ---------------------------------------------------------------------------------------------------
step "FreeHands"
if have uv || [ "$DRY" = yes ]; then
  if have freehands; then note "已经装过 freehands，这次会换成 $SOURCE"; fi
  if run "uv tool install --force --python 3.12 '$SOURCE'"; then
    refresh_path
    if [ "$DRY" = yes ]; then note "（只看不装）"
    elif have freehands; then ok "freehands 装好了：$(command -v freehands)"
    else
      bin=$(uv tool dir --bin 2>/dev/null)
      warn "装好了，但 $bin 不在你的 PATH 里。运行下面这条，再开一个新终端："
      note "uv tool update-shell"
    fi
  else
    bad "FreeHands 没装成，上面是 uv 自己的输出"
    FAILED="$FAILED FreeHands"
  fi
else
  bad "没有 uv，装不了 FreeHands。先装 uv：curl -LsSf https://astral.sh/uv/install.sh | sh"
  FAILED="$FAILED FreeHands"
fi

# ---------------------------------------------------------------------------------------------------
step "登录（要你自己在浏览器或设置里完成）"
codex_path=$(locate codex || true)
if [ -n "$codex_path" ]; then
  if "$codex_path" login status >/dev/null 2>&1; then ok "codex 已登录"
  else
    warn "codex 还没登录"
    if [ "$DRY" = no ] && ask "现在运行 codex login 吗？（会打开浏览器，用 ChatGPT 账号登录）"; then
      "$codex_path" login </dev/tty || bad "codex login 没有完成，之后再运行一次：codex login"
    else
      note "之后运行：codex login"
    fi
  fi
fi
if locate agy >/dev/null; then
  note "agy：第一次运行 agy 时会在浏览器里用 Google 账号登录（这里查不到登录状态）"
fi
if locate dsh >/dev/null; then
  if [ -n "${DEEPSEEK_API_KEY:-}" ]; then ok "dsh：环境变量 DEEPSEEK_API_KEY 已设置"
  else note "dsh：在 DeepSeek Harness 的设置里填 API key，并在 shell 的配置文件里 export DEEPSEEK_API_KEY=…（无头模式只从这个环境变量读）"; fi
fi

# ---------------------------------------------------------------------------------------------------
step "结果"
if [ "$DRY" = yes ]; then
  warn "以上只是计划，什么都没装。要真的装：去掉 --dry-run；用管道运行又没有终端时，加 --yes"
  exit 0
fi
case " $FAILED " in
  *" FreeHands "*)
    bad "${B}FreeHands 没装成${N}，上面有 uv 自己的输出。修好以后再运行一次这个安装命令。"
    others=$(printf '%s\n' $FAILED | grep -vx FreeHands | tr '\n' ' ')
    [ -n "$others" ] && note "另外还没装上：${others}"
    exit 1 ;;
esac

fh_path=$(command -v freehands 2>/dev/null || echo "$(uv tool dir --bin 2>/dev/null)/freehands")
fh_version=$(uv tool list 2>/dev/null | awk '$1 == "freehands" { sub(/^v/, "", $2); print $2; exit }')
say ""
say "   ${G}${B}✓ FreeHands 安装成功${N}${fh_version:+（版本 ${fh_version}）}"
note "命令在 ${fh_path}"
if [ -n "$FAILED$SKIPPED" ]; then
  say ""
  [ -n "$FAILED" ] && warn "还没装上：${FAILED}"
  [ -n "$SKIPPED" ] && warn "你跳过了：${SKIPPED}"
  note "FreeHands 照样能打开，但轮到缺的那个角色干活时会出错；装好以后重新打开即可（再运行一次这个安装命令也行）。"
fi
say ""
say "   下一步：进到一个 git 仓库，输入 ${B}freehands${N}"
if ! have freehands; then
  note "这个终端里还找不到 freehands：先运行 uv tool update-shell，再开一个新终端。"
fi
say ""
[ -n "$FAILED" ] && exit 1  # FreeHands is in, but something it needs is not: say so to a script that checks
exit 0
