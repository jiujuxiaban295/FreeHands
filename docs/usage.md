# FreeHands 使用手册

这一页是完整的参考：环境、每一条命令、终端界面、配置项、代码结构和测试。项目是什么、为什么做、架构长什么样，见 [README](../README.md)。

## 环境

- Python 3.12，只用标准库
- 真实运行需要本机装有并登录 `agy`（Antigravity CLI）和 DeepSeek Harness 桌面应用；`codex` 只在把某个角色换成 Codex 时才需要。dsh 命令行的路径可以用 `FREEHANDS_DSH` 指定
- 测试只用不调模型的假 harness，不花 token
- 终端界面要 Node.js 22.19 以上。它已经打包成一个文件提交在 `freehands/tui/` 里，运行时不需要 `npm install`；只有改界面才需要，见 [tui/README.md](../tui/README.md)
- 一键安装：`curl -fsSL https://raw.githubusercontent.com/jiujuxiaban295/FreeHands/main/install.sh | bash`，见仓库根目录的 `install.sh`

## 用法

```bash
python3 -m freehands init --repo /path/to/your/repo        # 不给 --repo 就新建一个空仓库
python3 -m freehands submit "我需要一个分页工具模块 pager.py……"
python3 -m freehands run                                    # 规划者读需求。它有要问的，就问一轮，然后退出码 3：等你回答
python3 -m freehands talk R-1                               # 看到目前为止的对话，和现在轮到谁
python3 -m freehands say R-1 "页码从 1 开始，非法参数报错"    # 用你自己的话回答，原样存档；然后再 run
python3 -m freehands start R-1                              # 或者："别再问了，用现有的信息写计划"；然后再 run
python3 -m freehands plan R-1                               # 规划者认为方向定了，验收者先看一遍代码，规划者再写计划；run 以退出码 3 停下：看计划
python3 -m freehands approve R-1                            # 同意就批准。不同意就 say R-1 "哪里不对"，规划者重写计划
python3 -m freehands run                                    # 实现 → 验收 → 返工 → 合并 → 交付报告
python3 -m freehands answer Q-1 0 --note "补充的话"          # 工作期间 FreeHands 问到你时回答
python3 -m freehands accept R-1                             # 交付之后验收；或 rework R-1 --note "哪里不对" 打回
python3 -m freehands reply R-1 --note "可以"                 # 或者只写一句话，由规划者判断是验收还是要改
python3 -m freehands status
python3 -m freehands log                                    # 存储上的每一次动作，包括被拒绝的
```

也可以在终端里用，效果和命令行一样。进到你的仓库里运行：

```bash
freehands                                                   # 或者 python3 -m freehands，等于 freehands tui
```

当前所在的 git 仓库就是项目（像编辑器打开文件夹一样）：工作合并回它当前的分支；空文件夹会新建一个仓库；有文件但还不是 git 仓库的，需要你先自己 `git init` 并提交一次。每个项目的记录存在它自己的 `.freehands` 文件夹里，不会出现在 `git status` 里；最近打开过的项目记在 `~/.freehands/projects.json`。

终端界面上只有你和 FreeHands 两方。写需求、回答规划者都在底部的输入框里；不想再被问，按 `ctrl+s`。计划写好后输入框里弹出"确认，开工 / 自定义输入…"；开工以后输入框隐去，只剩一行转圈的阶段和用时；FreeHands 问你时输入框带着选项弹回来，最后一项是"自定义输入…"；交付以后你写的话交给规划者判断是验收还是要改。`ctrl+o` 工作记录，`ctrl+r` 切换需求，`ctrl+n` 新需求，连按两次 `ctrl+c` 退出，正在跑的会话先停下，下次打开接着做。

写计划之前，你和规划者可以来回说几轮：规划者每轮把想问的一次问完，它认为方向定了就停；你随时可以说"开始"让它别再问，它会把替你做的假设写进计划摘要，计划仍然要你批准。批准时不能再加、删、改要求：有话就在批准之前说，规划者会按你的话重写计划。批准之后到交付之前，你只在 FreeHands 问到时回答。

规划者认为方向定了之后、写计划之前，验收者先看一遍现有的代码（设计文档 5.14）：系统把你和规划者的对话原样交给它，它告诉规划者相关的代码在哪、规划者的理解和你的话哪里不一致。这一步不用你做任何事；项目里还没有文件时系统跳过它；它没做成时计划照常写出来，计划上方会有一句提醒。

页面左边是需求列表，右边是一张打字台，只有你和 FreeHands 两方。纸垫上只放 FreeHands 最新要对你说的那一页：写计划前的提问、计划说明、工作期间的提问、挡住工作的问题、交付说明；一只像素袋鼠坐在纸垫上沿把它打出来。有新的一页时，旧的那页翻进左上角的小册子；你写的话原样存档，也直接进小册子，点小册子可以翻看。干活期间纸垫上只有一行阶段（"正在写代码，已经 3 分钟"），哪个 agent 做了什么、第几轮、花了多少 token，都收在右上角默认关闭的"工作记录"里。等你确认或回答时，输入框会写明你这次写的话会存成什么。

`run` 的退出码：0 表示全部交付或终止；3 表示有事等人（回答规划者的提问、确认计划、回答待决事项或验收交付，屏幕上会打印要执行的命令）；5 表示剩下的事只是在等某个账号的用量额度恢复（屏幕上会打印恢复时间；`run --wait` 会一直等到那时再接着做）；1 表示出错。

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
| `freehands/gitops.py` | 幂等的 git 操作：每个任务一个分支、提交实现者的全部改动（只过滤缓存、日志和过大的新文件）、提交号防重复、合并冲突 |
| `freehands/adapters/` | codex、dsh、ACP（agy）适配器，以及不调模型的假 harness |
| `freehands/prompts.py` | 给模型的固定提示词，不含任何任务内容 |
| `freehands/cli.py` | 命令行：人的输入原样写库的入口之一 |
| `freehands/timeline.py` | 从操作日志还原对话（只有人和 FreeHands 两方）和工作记录 |
| `freehands/gateway.py`、`freehands/runner.py` | 终端界面的后台：标准输入输出上一行一个 JSON；调度器在后台线程里跑 |
| `tui/` | 终端界面的源码（TypeScript，pi-tui），打包成 `freehands/tui/freehands-tui.mjs` |
| `tests/` | 规则测试、会话与工具面测试、全流程测试、崩溃恢复测试 |

## 测试

```bash
python3 -m unittest discover -s tests -t .
```

984 个 Python 测试，约 15 分钟，全部用不调模型的假 harness（`freehands/adapters/fake.py` + `tests/scenarios.py`），不花 token。

| 文件 | 覆盖 |
|---|---|
| `tests/test_rules.py` | 设计 5.6 每一条前提、5.7 每一格权限、自动规则、给规划者的留言和裁决、待决事项 |
| `tests/test_sessions.py` | 会话令牌、无进展计数、MCP 工具面、残留进程清理 |
| `tests/test_flow.py` | 从需求到交付的全流程：重做计划、先问再拆、实现者对缺陷留言、轮次上限、合并受阻、多需求 |
| `tests/test_v012_notes.py` | v0.12 阶段 1、2（设计 5.12）：给规划者留言、规划者裁决和改计划、只有规划者问人；九个经过调度器的重放 |
| `tests/test_v012_stage0.py` | v0.12 阶段 0：调度器提交实现者的全部改动，文件清单只是提示；两个并行的部分改了同一处时由单独的会话解冲突 |
| `tests/test_v012_talk.py` | v0.12 阶段 3（设计 5.13）：人和规划者在写计划之前对话，人的话原样存档；人说"开始"；人不同意计划时规划者重写 |
| `tests/test_v012_scan.py` | v0.12 阶段 4（设计 5.14）：写计划之前验收者扫描代码；没有扫描就没有计划；新的理解重新扫描或留用报告；扫描失败和空项目；六个经过调度器的重放 |
| `tests/test_recovery.py` | 在确定时刻强杀调度器后恢复 |
| `tests/test_fixes.py` | 三轮对抗审查发现的问题的回归测试，含 ACP 审批策略 |
| `tests/test_session_end_headless.py` | 会话按目标结束（命令行类 harness）：等后台任务、续接提醒、进程家谱、卡住和打转判定、工作区指纹、超时、中断 |
| `tests/test_session_end_acp.py` | 会话按目标结束（ACP）：等 agent 安静、自己接着说、退出、常驻助手进程 |
| `tests/test_session_end_goals.py` | 每种用途的目标判定，以及"先回复、等后台、再回复"的完整链路 |
| `tests/test_gateway.py` | 终端界面的后台：对话还原、各状态下能做什么、对话和"开始"、自己写的回答、管道协议 |
| `tests/test_tui.py` | 提交的终端界面打包文件和 `tui/` 源码一致，只依赖 Node 自带的模块 |

用真实 harness 跑通过一次场景 A（从需求到交付，4 个会话约 6 分钟，输入 token 约 80% 命中缓存），结果见设计文档附录 C 末尾；三家 harness 对后台任务的处理见 8.3 节。返工、异议、轮次上限这些路径只在假 harness 下验证过。
