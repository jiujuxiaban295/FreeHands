# FreeHands 的终端界面

TypeScript，建在 pi 的终端界面库 [`@earendil-works/pi-tui`](https://github.com/earendil-works/pi)（MIT）上。配色取自 pi 编码 agent 的深色和浅色主题；人说的话那一块参照了 pi 的用户消息组件。

界面被打包成一个文件 `freehands/tui/freehands-tui.mjs`，提交在仓库里，随 Python 包一起发出。**运行 FreeHands 只需要 Node 22.19 或更新的版本，不需要 `npm install`**；只有改界面的人才需要。

## 它和 Python 怎么配合

照 Hermes 的做法：界面（Node）占着终端，Python 管其余的一切。

1. 人运行 `freehands`（`freehands/cli.py` 的 `cmd_tui`）：把当前所在的仓库当作项目打开，找到 `node`，带上 `FREEHANDS_HOME` 和 `FREEHANDS_PYTHON` 启动这个文件。
2. 界面启动 `python -m freehands --home H gateway`（`freehands/gateway.py`），两边在标准输入输出上一行传一个 JSON：界面发请求，网关回结果；界面要显示的东西变了，网关就推一份新的状态。
3. 网关的标准输出只留给协议：一开始就把文件描述符 1 转到标准错误，调度器启动的 harness 写出来的东西不会混进来。界面把标准错误一直读走（存最后 200 行，显示在工作记录的末尾），管道不会被写满。
4. 人连按两次 `ctrl+c`：界面关掉网关的输入，网关停下调度器（正在跑的会话先收尾），然后退出。下次打开会接着做。

## 改界面

```bash
cd tui
npm install          # 第一次
npm test             # 纯逻辑和渲染宽度的单元测试
npm run typecheck
npm run build        # 打包到 ../freehands/tui/freehands-tui.mjs
```

改完 `tui/` 里的任何源码都要重新 `npm run build`，并把 `freehands/tui/` 一起提交。`tests/test_tui.py` 会比对源码和打包文件里的指纹，忘了重新打包它会失败。打包文件里带进去的第三方代码，许可证全文在 `freehands/tui/THIRD_PARTY.txt`；换依赖时要一起更新。

用假 harness 看效果：

```bash
H=$(mktemp -d)/home
python3 -m freehands --home $H init --planner fake:tests.scenarios:planner \
  --implementer fake:tests.scenarios:implementer --reviewer fake:tests.scenarios:reviewer
FH_PLAN_MODE=ask python3 -m freehands --home $H tui
```

## 必须守住的几件事

产品上的规矩见 `docs/design.md`，落到这个界面上是：

- **主界面只有人和 FreeHands 两方**（`src/view.ts` 的 `blocksOf`）。哪个 agent 做了什么、第几轮、内部编号，只出现在 `ctrl+o` 的工作记录里。
- **FreeHands 只在人要读或要做事的时候说话**：计划说明、提问、挡住工作的问题、交付说明。干活期间输入框隐去，只有一行阶段和用时。
- **要人选的时候，选项弹在输入框里**，最后一项是"自定义输入…"。中途提问只有在问题能"接着做"（存储里有 `resume` 效果的选项）时才给"自定义输入…"；轮次用完这类系统定死效果的问题，只能选给出的选项。
- **交付后人写的话交给规划者判断**（`reply`）：只说"可以"就结束这条需求，提了要改的就照打回处理。
- **每一行都不能超过终端宽度**，pi-tui 遇到超宽的行会报错。中文一个字占两列，用 `visibleWidth` 和 `truncateToWidth` 计算，不要用字符串长度。

## 目录

| 路径 | 内容 |
|---|---|
| `src/main.ts` | 入口：启动网关、终端和界面，处理退出 |
| `src/gateway.ts` | 网关进程和一行一个 JSON 的协议 |
| `src/app.ts` | 界面：对话、输入框或状态行、底栏，切换需求，工作记录 |
| `src/components.ts` | 人说的话、带提示的输入框、选项框、状态行、底栏、顶栏 |
| `src/view.ts` | 状态到画面的纯函数：对话块、输入框形态、状态词、工作记录的行 |
| `src/theme.ts` | pi 的深色和浅色配色；`FREEHANDS_THEME=light` 或 `dark` 可以指定 |
| `test/` | vitest 单元测试 |
| `build.mjs` | 用 rolldown 打包，并在文件头写上源码指纹 |
