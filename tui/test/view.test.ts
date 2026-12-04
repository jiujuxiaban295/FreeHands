import { describe, expect, it } from "vitest"
import { visibleWidth } from "@earendil-works/pi-tui"

import { ChoiceBox, Footer, PromptEditor, StatusLine } from "../src/components.ts"
import { Theme } from "../src/theme.ts"
import type { Item, State } from "../src/types.ts"
import { blocksOf, CUSTOM, elapsed, headline, inputOf, logLines, statusOf } from "../src/view.ts"

const base: State = {
  project: { name: "shop", path: "/code/shop" },
  requirements: [],
  selected: "R-1",
  detail: { requirement: { id: "R-1", text: "给导出接口加上按日期筛选", status: "approved" }, items: [], log: null },
  composer: { mode: "new" },
  running: false,
  error: "",
}

const st = (composer: State["composer"], items: Item[] = []): State => ({ ...base, composer, detail: { ...base.detail!, items } })

describe("the input box", () => {
  it("is an editor for a new requirement", () => {
    expect(inputOf({ ...base, selected: null, detail: null }, false)).toMatchObject({ kind: "editor", action: "submit" })
  })

  it("offers the plan as choices, the last one the person's own words, which go back into the conversation", () => {
    const input = inputOf(st({ mode: "approve", task: "T-1" }), false)
    expect(input).toMatchObject({ kind: "choice", question: "计划可以吗？" })
    expect(input.kind === "choice" && input.items.map((i) => i.label)).toEqual(["确认，开工", CUSTOM])
    expect(inputOf(st({ mode: "approve", task: "T-1" }), true)).toMatchObject({ kind: "editor", action: "say", back: true })
  })

  it("is an editor when the planner asks, with ctrl+s to stop the questions while that is open", () => {
    expect(inputOf(st({ mode: "talk", can_start: true }), false)).toMatchObject({ kind: "editor", action: "say", start: true })
    expect(inputOf(st({ mode: "talk", can_start: false }), false)).toMatchObject({ kind: "editor", start: false })
    expect(statusOf(st({ mode: "talk", can_start: true }))).toEqual({ text: "等你回答", tone: "warning" })
  })

  it("stays open before the plan, under the line that says what FreeHands is doing", () => {
    const items = [{ id: "live1", kind: "working", who: "freehands", ts: 1, doing: "看现有的代码", started: 100 }]
    const draft = { ...st({ mode: "working", can_start: true }, items), detail: { ...base.detail!, items, requirement: { ...base.detail!.requirement, status: "draft" } } }
    expect(inputOf(draft, false)).toMatchObject({
      kind: "editor", action: "say", start: true, status: { kind: "status", text: "正在看现有的代码", spinner: true },
    })
  })

  it("adds the custom answer only where the question takes one", () => {
    const free = inputOf(st({ mode: "answer", decision: "Q-1", question: "?", options: ["A", "B", "终止这个需求"], can_add_check: false, free: true }), false)
    expect(free.kind === "choice" && free.items.map((i) => i.label)).toEqual(["A", "B", "终止这个需求", CUSTOM])
    const fixed = inputOf(st({ mode: "answer", decision: "Q-2", question: "?", options: ["再给两轮", "终止这个需求"], can_add_check: true, free: false }), false)
    expect(fixed.kind === "choice" && fixed.items.map((i) => i.label)).toEqual(["再给两轮", "终止这个需求"])
    expect(inputOf(st({ mode: "answer", decision: "Q-1", question: "?", options: ["A"], can_add_check: false, free: true }), true))
      .toMatchObject({ kind: "editor", action: "answer", decision: "Q-1" })
  })

  it("is hidden while FreeHands works: one line with the stage", () => {
    const items = [{ id: "live1", kind: "working", who: "freehands", ts: 1, doing: "写代码", started: 100 }]
    expect(inputOf(st({ mode: "working" }, items), false)).toEqual({ kind: "status", text: "正在写代码", tone: "muted", spinner: true, since: 100 })
  })

  it("comes back at delivery, and the words go to the planner as a reply", () => {
    expect(inputOf(st({ mode: "accept", reports: 1 }), false)).toMatchObject({ kind: "editor", action: "reply" })
    expect(statusOf(st({ mode: "accept", reports: 1 }))).toEqual({ text: "等你验收", tone: "warning" })
  })
})

describe("the conversation", () => {
  it("has two voices, and a free answer shows only the words", () => {
    const blocks = blocksOf([
      { id: "1", kind: "requirement", who: "human", ts: 1, text: "做个东西" },
      { id: "2", kind: "plan", who: "freehands", ts: 2, summary: "这样做", voided: true },
      { id: "3", kind: "answer", who: "human", ts: 3, choice: null, text: "我自己的回答" },
      { id: "4", kind: "report", who: "freehands", ts: 4, text: "好了" },
      { id: "5", kind: "working", who: "freehands", ts: 5, doing: "写代码" },
      { id: "6", kind: "ask", who: "freehands", ts: 6, text: "给谁用？" },
      { id: "7", kind: "say", who: "human", ts: 7, text: "运营" },
      { id: "8", kind: "start", who: "human", ts: 8 },
    ])
    expect(blocks.map((b) => b.kind)).toEqual(["you", "say", "line", "you", "line", "say", "say", "you", "you"])
    expect(blocks[3]).toEqual({ kind: "you", text: "我自己的回答" })
  })

  it("names no internal ids in the work log's words for the person", () => {
    const lines = logLines([{ id: "e1", kind: "verdict", who: "reviewer", ts: 0, verdict: "approve" }])
    expect(lines[0].who).toBe("验收者")
  })

  it("cuts long titles and counts time in plain words", () => {
    expect(headline("一".repeat(50), 10)).toHaveLength(10)
    expect(elapsed(0, 10)).toBe("")
    expect(elapsed(100, 352)).toBe("4 分 12 秒")
  })
})

describe("what is drawn never exceeds the width", () => {
  const theme = new Theme(false)
  const fakeTui = { requestRender() {}, terminal: { rows: 30, columns: 40 } } as never

  for (const width of [20, 40, 100]) {
    it(`at ${width} columns`, () => {
      const editor = new PromptEditor(fakeTui, theme, { paddingX: 1 })
      editor.placeholder = "满意的话说一声，这条需求就结束；想改哪里也直接写"
      editor.focused = true
      const choice = new ChoiceBox("选一个：", [{ value: "0", label: "按北京时间" }, { value: "custom", label: CUSTOM }], theme, () => {})
      const status = new StatusLine(theme)
      status.text = "正在写代码"
      status.detail = "4 分 12 秒 · 需要你的时候会停下来问你"
      const footer = new Footer(theme)
      footer.left = "enter 发送 · ctrl+r 切换需求 · ctrl+o 工作记录 · ctrl+c 退出"
      footer.right = "等你验收"
      for (const c of [editor, choice, status, footer]) {
        for (const line of c.render(width)) expect(visibleWidth(line)).toBeLessThanOrEqual(width)
      }
      expect(editor.render(width).join("")).toContain("满意")
    })
  }
})
