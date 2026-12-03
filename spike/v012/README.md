# v0.12 可行性 spike（第一轮 2026-12-02，第二轮 2026-12-03）

这一组原型回答 [docs/v0.12-directions.md](../../docs/v0.12-directions.md) 里 S1 到 S4 能靠跑出来回答的部分。`freehands/`、`tests/`、`web/` 一行都没改：原型在运行时继承或调用正式代码。`refusals-audit.md` 是 spike 之前做的拒绝清单，原样保留。

| 文件 | 回答什么 | 怎么跑 | 花不花 token |
|---|---|---|---|
| `agy_probe.py` | S1：agy 能不能跨进程接着同一个会话说；S2：能不能用 ACP 权限拒掉读文件 | `python3 spike/v012/agy_probe.py <临时目录>` | 花，agy 三轮（见下） |
| `commit_paths.py` | S3：去掉文件清单之后怎么提交；两个部分改同一个文件时怎么合 | `python3 spike/v012/commit_paths.py`（几秒） | 不花 |
| `v012_store.py` | S1、S4 的存储原型：对话表、留言表和它们的动作 | 被 `replay_note.py` 引用 | 不花 |
| `replay_note.py` | S1 + S4：两轮对话、从人的话来的检查项不能删、实现者改了没人预见的文件并留言、规划者放行、改动进了交付 | `python3 spike/v012/replay_note.py`（几秒） | 不花 |
| `results/agy-probe.json` | `agy_probe.py` 的原始结果，本机路径已替换成 `<scratch>` | | |
| `e1/agy_turn.py` | 第二轮 E1、E3：真实 agy 的一轮，新开或 `session/load` 载回，所有权限请求拒掉 | 见下面 E1 的步骤 | 花，每次一轮 |
| `e1/planner_converse.md`、`e1/planner_plan.md` | E1：看不到代码的规划者的两段提示（对话、写计划） | 被拼进 agy 的输入 | |
| `e1/scan_prompt.md` | E1：验收者扫描的提示，`{conversation}`、`{reading}` 由系统填 | 交给 `codex exec` | |
| `results/e1/` | E1 的对话、规划者的理解、扫描报告、盲计划、对比、harness 调用记录 | | |
| `e2_conflict.py` | 第二轮 E2：解冲突会话经过调度器（`E2Scheduler` 子类） | `python3 spike/v012/e2_conflict.py`（几秒；`today` 跑今天的调度器做对比） | 不花 |
| `e2_store.py`、`e2_server.py`、`e2_agents.py` | E2 的存储子类、换了存储的 MCP 服务、假 harness 的脚本 | 被 `e2_conflict.py` 用 | 不花 |
| `results/e2/` | E2 四种情形的结果（会话顺序、留言、主分支上的文件、调度器输出） | | |
| `results/e3/agy-holes.json` | 第二轮 E3：agy 的工具清单、子代理、数据目录五轮探测 | | |

## 每个原型跑出来的结果

### `agy_probe.py`（真实 agy 1.5.19，2026-12-02 跑过一次）

调度器（这里是脚本）做了三件事：

1. 脚本启动进程 A（`agy acp`），在一个空目录里新开会话，说一轮："记住暗号 PAPAYA-7，只回 OK。" 然后脚本结束进程 A。
2. 脚本启动进程 B，用 `session/load` 载入同一个会话编号，问"暗号是什么"。agy 答 `PAPAYA-7`。
3. 脚本在进程 B 里再说一轮："读这个绝对路径的文件（在工作目录外）。" agy 发起一次 `read` 类的权限请求，脚本按"不许读"回了 `reject_once`，这次读取失败，agy 没有拿到内容，这一轮也没有回任何文字。

| 轮次 | 用时 | 输入 token（其中缓存） | 输出 token |
|---|---|---|---|
| 1 新会话 | 6.5 秒 | 10,815（0） | 45 |
| 2 载入后问暗号 | 8.2 秒 | 11,086（8,758） | 36 |
| 3 读工作目录外的文件 | 9.5 秒 | 11,284（9,037） | 195 |

合计约 3.3 万输入 token（1.8 万是缓存命中）、276 输出 token，默认模型 `gemini-4-neon-high`，没有挂 MCP 服务。

结论：

- agy 声明了 `loadSession` 和 `sessionCapabilities.resume/load`，并且跨进程载入真的接得上（验证过）。
- agy 读**工作目录里面**的文件不发权限请求（从 2026-12-02 评测的规划会话日志里读到：101 次 `read`，0 次权限请求）；读**工作目录外面**的文件会发 `read` 类权限请求，拒掉就读不到（验证过）。所以"空工作目录 + 拒掉 read/search 类请求"能让规划者读不到代码。
- 没有测的：`search` 类工具对工作目录外的路径会不会发权限请求；agy 的 `invoke_subagent`（评测日志里出现过，不发权限请求）派出去的子代理读工作目录外的文件时会不会发权限请求。

### `stage3_load_probe.py`（真实 agy 1.5.19，2026-12-03 跑过一次，阶段 3 实现之后）

这个探测用的不是原型，是正式的调度器、存储和 ACP 适配器（`Launch.resume_session`）。调度器在空目录里开了两次规划者的对话会话，不写计划：

1. 第 1 轮：新开会话。规划者读需求，调用 `reply` 说方向定了。
2. 人说了一轮。第 2 轮：适配器用 `session/load` 载入第 1 轮的会话；规划者再读一次，更新了它的理解。

| 轮次 | 用时 | 输入 token（其中缓存） | 输出 token |
|---|---|---|---|
| 1 新会话 | 35.0 秒 | 51,767（32,513） | 1,109 |
| 2 载入上一轮 | 27.2 秒 | 43,795（36,823） | 451 |

合计 62.2 秒，95,562 输入 token（69,336 是缓存命中），1,560 输出 token。结果在 `results/stage3-load-probe.json`。

结论：

- agy 经过正式的适配器跨进程接上了上一轮的会话。
- `session/load` 时传的 MCP 服务生效：第 2 轮的工具调用带的是第 2 轮的令牌（第 1 轮的令牌已经作废，沿用的话每次调用都会被拒绝）。
- agy 载入时重放的旧消息没有被算成第 2 轮的工具调用。
- 挂上 MCP 和正式提示词之后，载入的一轮是 4.4 万输入 token，不是第一轮探测的 1.1 万；这个很小的需求上，它只比新开的一轮少 15%。省下的主要是规划者不用重读代码和重新理解，这次探测在空目录里跑，量不到这一项。


### `stage4_scan_probe.py`（真实 Codex 0.172.0，2026-12-03 跑过一次，阶段 4 实现之后）

这个探测用的也是正式的调度器、存储和 Codex 适配器。脚本在临时目录里建一个 9 个文件的小项目（一个打招呼的命令），写好对话和规划者的理解（脚本写的，不是模型写的），然后只跑验收者的扫描会话这一个会话：

1. 系统调用 `begin_scan`，调度器把验收工作区切到主分支，开用途为 `scan` 的只读会话。
2. 验收者调用 `get_requirement` 读到对话和规划者的理解，读代码，调用一次 `report_scan` 交四节报告。

脚本在项目里埋了五样计划用得上的东西（重复注册会报错、一个测试列着全部语言、命令行在回退之前就拒绝不认识的语言、文档写着只支持英语、项目开着 mypy strict），并让规划者的理解在一处和人的话相反。

| 用时 | 输入 token（其中缓存） | 输出 token | 验收者跑的命令 | 工具调用 |
|---|---|---|---|---|
| 40.5 秒 | 138,445（119,552） | 1,154 | 4 条，都只读 | `get_requirement`、`report_scan` 各一次，没有被拒绝的 |

结果在 `results/stage4-scan-probe.json`（含整份报告）。

结论：

- 固定的提示词加工具读取这条路走得通：验收者没有被贴进任何需求内容，自己从存储读到了对话和理解。
- 埋的五样全部在报告的 `code` 一节里；理解和人的话相反的那一处在 `departs` 一节里，引了两边的原话。
- 报告四节一共 1533 个字符，远在上限之内；仓库没有被改。
- 没有试到的：扫描提出要人定的事（这次 `decide` 是空的，对话已经定了）；大仓库上的开销；真实的规划者拿到报告后怎么写计划。

不花钱地照同样的步骤跑一遍：`python3 spike/v012/stage4_scan_probe.py --reviewer fake:tests.scenarios:reviewer /tmp/out.json`。

### `commit_paths.py`（跑过，全部符合预期）

| 情形 | 结果 |
|---|---|
| A 今天：部分拥有 `app.py`，实现者顺手修了 `tests/test_registry.py` | 存储的提交只收 `app.py`，测试文件被留下，不报错（D1 复现） |
| B 不按清单，只过滤缓存和超过 1 MB 的文件 | 测试文件进了提交；`scratch.log` 被过滤掉 |
| C 两个并行部分改同一个文件的不同行 | 两次 `merge_into` 都成功，两处改动都在需求分支上 |
| D 两个并行部分改同一行 | 今天第二次 `merge_into` 抛 `GitError`，调度器会把它变成问人的问题；改法：把需求分支合进第二个部分自己的工作区（复用 `merge_main_into`），解冲突的会话改好文件，`commit_merge` 放开全部路径，再 `merge_into` 成功 |

### `replay_note.py`（跑过，符合预期）

同一个故事跑两遍，故事照 api-workflow 那次运行改小：计划只列了 `actions.py`，实现者还得改 `tests/test_registry.py`。

| | 今天 | v0.12 原型 |
|---|---|---|
| 对话 | 无 | 规划者问一轮，状态变 `talking`（调度器在这里会以退出码 3 停下）；人答一句；规划者说"清楚了"，再建计划 |
| 规划者在轮到人说话时建计划 | — | 存储拒绝 |
| 从人的话来的检查项 | — | 规划者引用人那句回答，检查项标成 `from_person`；规划者想删它，存储拒绝 |
| 提交 | 测试文件被留下 | 测试文件进了提交 |
| 留言 | — | 实现者留了一条要裁决的留言；提交后任务停在 `noted`；规划者 `let_through` 后任务回到 `developed` |
| 交付后主分支上有没有测试的修改 | 没有 | 有 |

这个回放没有经过调度器和假 harness：调度器那几步（建工作区、提交、合并、建集成任务）是脚本按 `_step_plan` 的顺序直接调用的。所以它证明的是存储规则和 git 路径能走通，不证明调度器的接法。

## 第二轮

### E1：看不到代码的规划者 + 一次扫描（真实 agy 3 轮、真实 Codex 1 次）

评测的计分材料（约束清单、隐藏测试、人的意图、`.seed/trees`、`.seed/runs`）和项目路径都不能到 harness 手里，所以 E1 不是一个一键脚本，是按下面的步骤手动跑的。`<tmp>` 是 `mktemp -d` 建的目录。

1. 在 m4-bench 工作区里调用 `evalset.workrepo.make('api-cache-purge', '<tmp>/repo')`。`run-tests` 里写着项目里的解释器路径：把那个 venv 拷到 `<tmp>/venv`，把 `run-tests` 改成用它，删掉 `.git` 重新 `git init` 提交一次，仓库里就没有项目路径了。
2. 把 `agy_probe.py` 和 `e1/agy_turn.py` 拷到 `<tmp>/bin`。之后每条命令都先 `cd <tmp>`，用 `env -i HOME=… USER=… PATH=…` 起，命令行里不出现项目路径。
3. 第 1 轮：`e1/planner_converse.md` 加需求原文，`python3 bin/agy_turn.py new <tmp>/planner io/t1.txt io/t1.json`（`<tmp>/planner` 是空目录）。
4. 第 2 轮：人后补的那句话，`python3 bin/agy_turn.py load <tmp>/planner <会话编号> io/t2.txt io/t2.json`。
5. 扫描：把对话和规划者的理解填进 `e1/scan_prompt.md`，`codex exec --json -s read-only -m gpt-6.1-terra -c model_reasoning_effort="medium" -c features.memories=false -c features.chronicle=false`（再加关浏览器、电脑操作插件的 `-c`）`--skip-git-repo-check -C <tmp>/repo -`，提示从标准输入给。
6. 第 3 轮：`e1/planner_plan.md` 加扫描报告，`agy_turn.py load …`。

结果：规划者第一轮就说方向定了，没有问题；扫描 101 秒；盲计划能照着做，检查项覆盖需求 15 条约束中的 15 条（评测计划 14 条）。对比在 `results/e1/5-comparison.md`，开销在 `results/e1/harness-log.json`。agy 三轮没有工具调用、没有权限请求；Codex 13 条命令里 12 条在仓库副本里，1 条读的是它自己的插件说明。

### E2：解冲突会话经过调度器（不花 token）

`e2_conflict.py` 用真的 `Scheduler`（子类 `E2Scheduler`）、真的存储（子类 `E2Store`，建在第一轮的 `V012Store` 上）和假 harness。假 harness 起 MCP 服务时，`e2_agents.py` 把它换成 `e2_server.py`：原样的 `freehands/mcp_server.py`，只是存储换成 `E2Store`。

| 情形 | 结果 |
|---|---|
| `clean` | 第二个部分合并冲突 → 解冲突会话 → 合进需求分支 → 整体验收 → `awaiting_acceptance`；问人 0 次；`LANGS` 两种语言都在；测试文件没人改，主分支上的测试不通过（整体验收要抓的就是这种） |
| `extra` | 同上，解冲突会话还改了测试文件并留了告知留言；主分支上的测试通过 |
| `giveup` | 解冲突会话留要裁决的留言后结束 → 部分停在 `noted` → 规划者的 `notes` 会话拒绝并写明怎么解 → 第二个解冲突会话照着解完 → 同上；问人 0 次 |
| `today` | 今天的调度器：两个部分对 `registry.py` 的改动都被丢掉（D1），交付里 `LANGS` 没变，也没人被问 |

调度器和存储改了哪些、多少行，见 `docs/v0.12-directions.md` 的 E2 一节。

### E3：agy 的搜索和子代理（真实 agy 5 轮）

用 `e1/agy_turn.py` 在空目录里起 agy，旁边放一个带随机暗号的文件，所有权限请求拒掉。

1. agy 1.5.19 没有文件搜索、列目录、按名找文件的工具（它列出的 18 个工具都在 `results/e3/agy-holes.json`）。
2. 子代理读文件、跑 shell，权限请求都经同一个 ACP 连接到客户端，拒掉就失败。暗号没漏。
3. agy 用 `read_file` 读自己数据目录（`~/.gemini/antigravity-cli/brain/`）里**别的会话**的记录，不发权限请求，读到了。这是新口子（D21）。
