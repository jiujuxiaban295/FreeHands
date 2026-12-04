# FreeHands

让多个现成的编码 Agent 通过一份共享的、带规则的结构化状态协作完成"规划 → 实现 → 验收 → 返工"。人只在几个固定的点介入：提需求、确认计划、回答待决事项。

设计见 [docs/design.md](docs/design.md)，可行性原型和实测日志见 [spike/](spike/)。开发过程中遇到的问题、解决办法和下一阶段方向见 [docs/devlog-2026-11-27.md](docs/devlog-2026-11-27.md)。

## 安装

```bash
curl -fsSL https://raw.githubusercontent.com/jiujuxiaban295/FreeHands/main/install.sh | bash
```

安装脚本（`install.sh`）先查这台机器：git、Node（终端界面要 22.19 以上）、uv（用来装 FreeHands，没有 Python 3.12 时它自己带一个），以及三个编码 agent：agy（规划）、dsh（实现）、codex（验收）。缺哪个就说用哪条命令装，问你 `[y/N]`，按 y 才装。有 Homebrew 时都用 Homebrew 装（Mac 上没有 Homebrew 会先问要不要装它）；没有时 agy 用官方安装脚本，codex 和 dsh 用 npm。不用 sudo。最后用 `uv tool install` 装 FreeHands，并告诉你三个 agent 各自怎么登录：codex 能查到登录状态，没登录会问你要不要现在运行 `codex login`；agy 和 dsh 查不到，只说该做什么。

- `… | bash -s -- --dry-run`：只看不装，打印每一步会运行的命令。
- `… | bash -s -- --yes`：不问，缺的全装。没有终端（比如在 CI 里）又没加 `--yes` 时，脚本只打印计划。
- `--ref 分支名`（或环境变量 `FREEHANDS_REF`）：装 FreeHands 的哪个分支，默认 `main`。

装好以后，进到任何一个 git 仓库输入 `freehands`。已经装了的 agent 版本和 FreeHands 验证过的不一样时，脚本只提示，不拦。

## 环境

- Python 3.12，只用标准库
- 真实运行需要本机装有并登录 `agy`（Antigravity CLI）和 DeepSeek Harness 桌面应用；`codex` 只在把某个角色换成 Codex 时才需要。dsh 命令行的路径可以用 `FREEHANDS_DSH` 指定
- 测试只用不调模型的假 harness，不花 token
- 终端界面要 Node.js 22.19 或更新的版本。它已经打包成一个文件提交在 `freehands/tui/` 里，运行时不需要 `npm install`；只有改界面才需要，见 [tui/README.md](tui/README.md)

## 用法

```bash
python3 -m freehands init --repo /path/to/your/repo        # 不给 --repo 就新建一个空仓库
python3 -m freehands submit "我需要一个分页工具模块 pager.py……"
python3 -m freehands run                                    # 规划者拆计划，然后退出码 3：等人确认
python3 -m freehands plan R-1                               # 看计划
python3 -m freehands approve R-1 --add "人追加的检查项"      # 或 replan R-1 --note "为什么重做"
python3 -m freehands run                                    # 实现 → 验收 → 返工 → 合并 → 交付报告
python3 -m freehands reply R-1 --note "可以"                # 或 accept R-1 / rework R-1 --note "哪里不对"
python3 -m freehands status
python3 -m freehands log                                    # 存储上的每一次动作，包括被拒绝的
```

也可以在终端里用对话的方式做同样的事。在你的仓库里直接运行：

```bash
cd /path/to/your/repo
python3 -m freehands                                        # 等于 freehands tui
```

当前所在的 git 仓库就是项目（像编辑器打开文件夹一样）：工作合并回它当前的分支；空文件夹会新建一个仓库；有文件但还不是 git 仓库的，需要你先自己 `git init` 并提交一次。每个项目的记录存在它自己的 `.freehands` 文件夹里，不会出现在 `git status` 里。

界面用 pi 的终端界面库 pi-tui 写成，只有你和 FreeHands 两方：上面是对话，下面是输入框。

- 写下需求，回车发出。FreeHands 给出计划后，输入框里弹出选项"开始做 / 自定义输入…"，方向键选，回车确定；选"自定义输入…"就变回输入框，写你对计划的意见，esc 回到选项。
- 开始做以后输入框隐去，只剩一行转圈的阶段和用时（"正在写代码 · 4 分 12 秒"）。中途有问题要问你时，输入框带着选项弹回来，最后一项同样是"自定义输入…"（只有系统定死效果的问题，比如轮次用完时，要从给出的选项里选）。
- 交付以后输入框回来，只有一句浅色提示。代码这时已经在你的分支上了；你写的话交给规划者判断：只是说"可以"，这条需求就结束；提了要改的地方，就照打回处理，返工后再交给你。
- `ctrl+o` 打开工作记录（哪个 agent 做了什么、第几轮、被拒绝的操作），`ctrl+r` 切换需求，`ctrl+n` 新需求。连按两次 `ctrl+c` 退出；正在跑的会话会先停下，下次打开接着做。

`run` 的退出码：0 表示全部交付或终止；3 表示有事等人（确认计划或回答待决事项，屏幕上会打印要执行的命令）；5 表示剩下的事只是在等某个账号的用量额度恢复（屏幕上会打印恢复时间；`run --wait` 会一直等到那时再接着做）；1 表示出错。

检查各家 harness 是否还能按适配器的方式接上（会用你的账号发起真实调用）：`python3 -m freehands.probe codex dsh agy`；按验收者的角色和模型检查 agy：`python3 -m freehands.probe --role reviewer --model gpt-6.1-terra --effort medium codex`。

状态全部存在 `--home` 目录里（默认 `./.freehands`，也可以用 `FREEHANDS_HOME` 指定），包括存储、两个工作区和每个会话的原始日志。调度器随时可以被杀掉，重新运行 `run` 就会接着跑。

每个角色用哪个 harness 是配置项，默认规划者 `agy`、实现者 `dsh`、验收者 `codex`。验收者的模型固定写在配置里（`gpt-6.1-terra`，推理程度 `medium`），不跟着 Codex 自己的全局配置变。模型是 `model.<角色>`、推理程度是 `effort.<角色>`，都用 harness 自己的名字；`model` Codex 和 ACP 的 agent 都认，`effort` 目前只有 Codex 认（agy 的模型名里本来就带思考程度）。验收者不是 Codex 时，跑在 macOS 自带的沙箱（`sandbox-exec`）里：能跑测试，只能写它自己的临时目录，改不了被验收的代码：

```bash
python3 -m freehands config model.reviewer gpt-6.1-terra          # 验收者的模型（新建的目录默认就是这个）
python3 -m freehands config effort.reviewer medium                # 推理程度
python3 -m freehands config harness.reviewer agy                  # 改用 agy 验收，再配上它的模型名：
python3 -m freehands config model.reviewer claude-sonnet-5-5-medium
python3 -m freehands config harness.implementer "acp:dsh acp"   # 让 dsh 也走 ACP
python3 -m freehands config parallel 3                           # 最多同时跑几个会话（不同需求之间并行，默认 3）
python3 -m freehands config stall 1800                           # 多久没有任何动静算卡住（默认 900 秒）
python3 -m freehands config churn 3600                           # 一直有输出、但代码和状态都没变化多久算打转（默认 1800 秒）
python3 -m freehands config timeout 0                            # 可选的总时限，默认 0：不设，长任务可以一直跑
```

## 代码结构

| 路径 | 内容 |
|---|---|
| `freehands/store.py` | 本体存储：对象、状态机、所有规则、会话令牌、操作日志 |
| `freehands/tools.py` | 每个角色和用途能看到的工具 |
| `freehands/mcp_server.py` | 把存储的动作暴露成 MCP 工具，身份只来自会话令牌 |
| `freehands/scheduler.py` | 读状态、做一件事的调度循环 |
| `freehands/gitops.py` | 幂等的 git 操作：每个任务一个分支、只提交任务的文件、提交号防重复 |
| `freehands/adapters/` | codex、dsh、ACP（agy）适配器，以及不调模型的假 harness |
| `freehands/prompts.py` | 给模型的固定提示词，不含任何任务内容 |
| `freehands/cli.py` | 命令行：人的输入原样写库的入口之一，也负责启动终端界面 |
| `freehands/timeline.py` | 从操作日志还原对话（只有人和 FreeHands 两方）和工作记录 |
| `freehands/gateway.py`、`freehands/runner.py` | 终端界面的后台：标准输入输出上一行一个 JSON；调度器在后台线程里跑 |
| `tui/` | 终端界面的源码（TypeScript，pi-tui），打包成 `freehands/tui/freehands-tui.mjs` |
| `tests/` | 规则测试、会话与工具面测试、全流程测试、崩溃恢复测试 |

## 测试

```bash
python3 -m unittest discover -s tests -t .
cd tui && npm test                                           # 终端界面的单元测试（要先 npm install）
```

692 个 Python 测试，约 12 分钟，全部用不调模型的假 harness（`freehands/adapters/fake.py` + `tests/scenarios.py`），不花 token。

| 文件 | 覆盖 |
|---|---|
| `tests/test_rules.py` | 设计 5.6 每一条前提、5.7 每一格权限、自动规则、待决事项的每种效果 |
| `tests/test_sessions.py` | 会话令牌、无进展计数、MCP 工具面、残留进程清理 |
| `tests/test_flow.py` | 从需求到交付的全流程：重做计划、先问再拆、异议、轮次上限、合并受阻、多需求 |
| `tests/test_recovery.py` | 在确定时刻强杀调度器后恢复 |
| `tests/test_fixes.py` | 三轮对抗审查发现的问题的回归测试，含 ACP 审批策略 |
| `tests/test_session_end_headless.py` | 会话按目标结束（命令行类 harness）：等后台任务、续接提醒、进程家谱、卡住和打转判定、工作区指纹、超时、中断 |
| `tests/test_session_end_acp.py` | 会话按目标结束（ACP）：等 agent 安静、自己接着说、退出、常驻助手进程 |
| `tests/test_session_end_goals.py` | 每种用途的目标判定，以及"先回复、等后台、再回复"的完整链路 |
| `tests/test_gateway.py` | 终端界面的后台：对话还原、各状态下能做什么、自己写的回答、管道协议 |
| `tests/test_tui.py` | 提交的终端界面打包文件和 `tui/` 源码一致，只依赖 Node 自带的模块 |

用真实 harness 跑通过一次场景 A（从需求到交付，4 个会话约 6 分钟，输入 token 约 80% 命中缓存），结果见设计文档附录 C 末尾；三家 harness 对后台任务的处理见 8.3 节。返工、异议、轮次上限这些路径只在假 harness 下验证过。
