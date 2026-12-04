<p align="center">
  <img src="docs/assets/logo.svg" width="72" alt="FreeHands">
</p>

<h1 align="center">FreeHands</h1>

<p align="center">
  让几个现成的编码 Agent 自己把一份需求做完：规划、实现、验收、返工。<br>
  人只做四件事：提需求、确认计划、回答问题、验收交付。
</p>

---

## 背景

用 Agent 写代码时，一个 Agent 写完，通常还要再请一个 Agent 交叉检查。检查出问题就要返工，返工完还要再查。这个来回本身不难，难的是中间每一步都要人在场。

现成的编排做法大多让 Agent 之间传一段文字：一个 Agent 把任务写成一段话交给另一个，另一个再回一段话。代码可以通过 git 仓库流转，但关于代码的讨论（任务怎么拆、接口怎么约定、缺陷是什么）全是自然语言，系统读不懂，也管不住。

FreeHands 不自己实现 Agent。它接入现成的编码 Agent（Antigravity、DeepSeek Harness、Codex），只做一件事：管好它们之间的协作。

## 为什么做这个项目

我在实习里用 Agent 辅助开发时，自己成了 Agent 之间的传话人。验收的 Agent 说"第 3 个函数的边界有问题"，我要先读懂，补上上下文，再转述给写代码的 Agent。写代码的 Agent 改完，我再转述回去请验收的 Agent 复查。每一步都要我在场。

同时跟进几个需求时，这件事就做不下去了。我想要的是：我把需求说清楚，确认一次计划，然后离开；回来时看到的是做完的、另一个 Agent 已经检查过的代码。

## 它解决什么

| 痛点 | 以前 | FreeHands 的做法 |
|---|---|---|
| 人是 Agent 之间的消息总线 | 验收者发现问题，人读懂后转述给实现者，改完再转述回去 | 验收者把缺陷登记到存储里。任务状态变成"返工"，调度器据此启动实现者，实现者自己读缺陷 |
| 转述会失真，进度看不清 | 自然语言传话会丢信息，系统无法从一堆对话里判断任务做到了哪一步 | Agent 之间不传话。需求、计划、任务、检查项、缺陷都是存储里的对象，任务做到哪一步由状态说了算 |
| 协作规则只写在提示词里 | "有缺陷没关就不能通过"靠模型自觉 | 规则写在存储里。实现者不能验收自己的工作；缺陷没关闭时，"通过"这个动作会被拒绝并留下记录 |
| 人的话在传递中被改写 | 编排者把人的要求总结一遍再往下传 | 人的每一句话原样存档，任何 Agent 都改不了。规划者写检查项时必须逐字引用 |
| 计划赶不上变化 | 计划定死之后，Agent 遇到计划外的情况只能硬着头皮做，或者停下来问人 | 实现者和验收者遇到计划外的情况时给规划者留言。规划者放行、改计划，或者去问人 |
| 中途断了要从头来 | 进程一死，对话上下文就没了 | 状态全部落盘。调度器随时可以被杀掉，重新运行就接着做 |

## 架构

### 总览

```mermaid
flowchart TB
    P(["人"])
    DB[("存储（SQLite）<br/>需求、对话、计划、任务、缺陷、留言、操作日志<br/>每一次动作都按角色和状态校验")]
    subgraph S["调度器：读状态，决定下一步启动谁，每一步新开一个会话"]
        PL["规划者<br/>Antigravity"]
        IM["实现者<br/>DeepSeek Harness"]
        RV["验收者<br/>Codex"]
    end
    G[("git 仓库<br/>每个任务一个分支")]
    P <-- "提需求、对话、确认计划、验收交付" --> DB
    DB <-- "MCP 工具" --> PL
    DB <-- "MCP 工具" --> IM
    DB <-- "MCP 工具" --> RV
    IM -- "写代码" --> G
    RV -- "读代码、跑测试" --> G
```

三个 Agent 之间没有任何直接的连线。每个 Agent 只通过 MCP 工具读写存储，存储在每一次动作前检查"这个角色在这个状态下能不能做这件事"。调度器不替任何 Agent 传话，它只读状态，决定下一步该启动谁；实现者交回的改动也由调度器提交和合并。

### 三个角色

| 角色 | 默认接入 | 做什么 | 不能做什么 |
|---|---|---|---|
| 规划者 | Antigravity（`agy`） | 和人对话，写计划和检查项，裁决留言，写交付报告。它是唯一和人说话的 Agent | 不能改人说过的话；不能替人批准计划或验收交付 |
| 实现者 | DeepSeek Harness（`dsh`） | 在任务自己的分支上写代码，修缺陷。遇到计划外的情况给规划者留言 | 不能验收自己的工作；不能直接问人 |
| 验收者 | Codex | 写计划前扫描一遍现有代码；实现完成后逐条核对检查项，登记缺陷 | 不能改被验收的代码；不能直接问人 |

每个角色接入哪个 Agent 是配置项，可以换。

### 一份需求怎么走完

```mermaid
flowchart TB
    subgraph before["开工之前：人在场"]
        direction LR
        A["人提需求"] --> B["人和规划者对话"] --> C["验收者扫描代码"] --> D["规划者写计划"] --> E{"人确认计划"}
        E -- "不同意，接着说" --> B
    end
    subgraph after["开工之后：人可以离开"]
        direction LR
        F["实现者写代码"] --> G["验收者检查"] --> H["合并，规划者写交付报告"] --> I{"人验收交付"}
        G -- "有缺陷" --> F
        I -- "打回" --> F
    end
    before -- "人确认了计划" --> after
```

1. **人提需求。** 存储原样存下人的话。
2. **人和规划者对话。** 规划者把想问的一次问完，人用自己的话回答，来回几轮都可以。人随时可以说"开始"，让规划者别再问。
3. **验收者扫描代码。** 系统把对话原样交给验收者。验收者告诉规划者相关的代码在哪，以及规划者的理解和人的话哪里不一致。
4. **规划者写计划。** 计划是一张任务依赖图，没有依赖的部分并行开发。每个部分带着可以逐条核对的检查项。
5. **人确认计划。** 人不同意就接着说，规划者按人的话重写。
6. **实现者写代码，验收者检查。** 验收者登记缺陷，实现者修，验收者复查。这个循环不经过人。
7. **合并和交付。** 调度器把通过的分支合并回去，规划者写一份给人看的交付报告。并行的部分改到同一处时，调度器另开一个会话专门解冲突。
8. **人验收交付。** 人接受，或者用自己的话打回。

### 系统强制的规则

这些规则不在提示词里，在存储的代码里。每一条都有不经过模型的测试。

- 人的话原样存档，任何 Agent 都不能修改。
- 只有人能批准计划，只有人能验收交付。
- 实现者不能让自己的任务通过验收。
- 任务上还有没关闭的缺陷时，验收者不能让它通过。
- 来自人的检查项和缺陷，任何 Agent 都不能自行删掉。规划者只有逐字引用人后来说的话，才能替换一条来自人的检查项。
- 写计划之前必须有一次代码扫描的记录。
- 每一次动作都记进操作日志，被拒绝的也记。

### 代码在哪

| 路径 | 内容 |
|---|---|
| `freehands/store.py` | 存储：对象、状态机、全部规则、操作日志 |
| `freehands/mcp_server.py` | 把存储的动作暴露成 MCP 工具 |
| `freehands/scheduler.py` | 调度器：读状态，决定下一步启动谁 |
| `freehands/gitops.py` | git 操作：每个任务一个分支，提交，合并，冲突 |
| `freehands/adapters/` | 接入各家 Agent 的适配器，以及测试用的脚本化 Agent |
| `freehands/prompts.py` | 给 Agent 的固定提示词，不含任何任务内容 |
| `freehands/gateway.py`、`tui/` | 终端界面：Python 一侧的网关，和用 pi-tui 写的界面 |

## 在真实需求上跑过

我在开源项目 Wagtail（一个 Django 内容管理系统）上验证了一份真实需求：为 v3 接口开放审核流程。需求按 Wagtail 的真实 issue 编写，由一个 LLM 模拟提需求的人，三个真实的 Agent 从头做到交付，评分用 Agent 看不到的测试。

| 项目 | 结果 |
|---|---|
| 需求 | 为 v3 接口开放审核流程：14 个接口，5 种流转动作 |
| 用时 | 约 54 分钟 |
| 交付的改动 | 15 个文件，约 5300 行 |
| 官方维护者为这个功能写的接口测试 | 需求范围内的 97 个通过 91 个（93.8%） |
| 人做了什么 | 补充一句要求，确认一次计划 |

97 这个数是这样来的：Wagtail 的维护者为这个功能写了 104 个接口测试，其中 7 个测的是维护者额外做的、需求里没有的功能，不计入。测试按需求里写明的接口地址去找接口，错误只比对类型，不比对提示的原文。同一份测试在维护者自己的实现上是 104 个全过。

这份需求只跑了一次。评测集和运行记录不在这个分支里。

## 启动

### 一键安装

```bash
curl -fsSL https://raw.githubusercontent.com/jiujuxiaban295/FreeHands/main/install.sh | bash
```

安装脚本先查 git、Node、uv 和三个 Agent（agy、dsh、codex），缺哪个就说用哪条命令装，问你 `[y/N]`，按 y 才装；有 Homebrew 时都用 Homebrew 装，不用 sudo。最后用 uv 装好 FreeHands，并告诉你每个 Agent 怎么登录。`… | bash -s -- --dry-run` 只看不装。

### 环境

- Python 3.12，只用标准库，不需要安装依赖。
- 真实运行需要本机装好并登录 `agy`（Antigravity CLI）、DeepSeek Harness 桌面应用和 `codex`。
- 终端界面要 Node.js 22.19 以上。界面已经打包成一个文件提交在仓库里，运行时不需要 `npm install`。

### 先不花 token 试一遍

仓库自带一套脚本化的 Agent，不调用任何模型。用它可以把整个流程走一遍：

```bash
git clone https://github.com/jiujuxiaban295/FreeHands.git
cd FreeHands

python3 -m freehands init \
  --planner fake:tests.scenarios:planner \
  --implementer fake:tests.scenarios:implementer \
  --reviewer fake:tests.scenarios:reviewer

python3 -m freehands submit "我需要一个分页工具模块 pager.py"
python3 -m freehands run            # 规划者写出计划后停下，等人确认
python3 -m freehands plan R-1       # 看计划
python3 -m freehands approve R-1    # 确认
python3 -m freehands run            # 实现、验收、返工、合并、交付
python3 -m freehands status         # 看结果
python3 -m freehands log            # 看存储上的每一次动作
```

### 在终端里用

```bash
cd /path/to/your/repo
freehands                           # 或者 python3 -m freehands
```

当前所在的 git 仓库就是项目。界面上只有人和 FreeHands 两方：FreeHands 只在需要人读或者需要人做决定时说话。

- 写下需求，回车发出。规划者有要问的就在对话里问你，你直接在输入框里回答；不想再被问，按 `ctrl+s`，它就用现有的信息写计划。开工之前输入框一直都在，想补充随时可以说。
- 计划写好后，输入框里弹出"确认，开工 / 自定义输入…"。选"自定义输入…"写下哪里不同意，规划者按你的话重写计划。
- 开工以后输入框隐去，只剩一行转圈的阶段和用时。规划者有问题时，输入框带着选项弹回来，最后一项是"自定义输入…"。
- 交付以后输入框回来。你写的话交给规划者判断：只是说"可以"，这条需求就结束；提了要改的，就照打回处理。
- `ctrl+o` 工作记录，`ctrl+r` 切换需求，`ctrl+n` 新需求，连按两次 `ctrl+c` 退出（下次打开接着做）。

### 在命令行里用

```bash
python3 -m freehands init --repo /path/to/your/repo    # 不给 --repo 就新建一个空仓库
python3 -m freehands submit "我需要……"
python3 -m freehands run                               # 有事等人时停下，并打印下一步该执行的命令
python3 -m freehands talk R-1                          # 看对话，以及现在轮到谁
python3 -m freehands say R-1 "页码从 1 开始"            # 用自己的话回答规划者
python3 -m freehands start R-1                         # 或者：别再问了，开始写计划
python3 -m freehands approve R-1                       # 确认计划
python3 -m freehands accept R-1                        # 验收交付
python3 -m freehands reply R-1 --note "可以"            # 或者只写一句话，由规划者判断是验收还是要改
```

### 跑测试

```bash
python3 -m unittest discover -s tests -t .
```

一共 984 个 Python 测试，约 15 分钟，全部使用脚本化的 Agent，不花 token；终端界面另有 13 个单元测试（`cd tui && npm test`）。

## 文档

| 文档 | 内容 |
|---|---|
| [使用手册](docs/usage.md) | 每一条命令、终端界面、配置项、退出码、测试清单 |
| [设计文档](docs/design.md) | 完整的设计，每一条都标了验证到什么程度 |
| [v0.12 的方向和决定](docs/v0.12-directions.md) | "规划者居中"这一版为什么这样改，每个决定是怎么定的 |
| [开发记录](docs/devlog-2026-11-27.md) | 第一版的实现过程和遇到的问题 |
