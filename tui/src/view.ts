// What the screen shows for a state: pure functions, so they can be tested without a terminal.
//
// Two voices only: the person and FreeHands (design: the person talks to FreeHands, never to the agents behind
// it). FreeHands speaks only when the person must read or act; while it works there is one status line.

import type { Composer, Item, LogItem, Requirement, State } from "./types.ts"

export type Block =
  | { kind: "you"; text: string }
  | { kind: "say"; markdown: string }
  | { kind: "line"; text: string; tone: "muted" | "warning" | "success" | "error" }

export type Status = { kind: "status"; text: string; tone: "muted" | "warning" | "error"; spinner: boolean; since?: number }

/** What sits at the bottom, above the key hints. Before the plan is approved the person may always speak (v0.12,
 * design 5.13), so the editor can come with the planner's status line above it, and `start` says whether ctrl+s
 * ("stop asking, plan with what you have") is open. */
export type Input =
  | { kind: "editor"; action: "submit" | "say" | "answer" | "reply"; placeholder: string; decision?: string; back: boolean
      start?: boolean; status?: Status }
  | { kind: "choice"; question: string; items: { label: string; value: string }[]; decision?: string }
  | Status

export const CUSTOM = "自定义输入…"
const CUSTOM_VALUE = "custom"

export function headline(text: string, max = 40): string {
  const first = (text || "").trim().split("\n")[0].trim()
  return [...first].length > max ? [...first].slice(0, max - 1).join("") + "…" : first
}

export function blocksOf(items: Item[]): Block[] {
  const out: Block[] = []
  for (const i of items) {
    switch (i.kind) {
      case "requirement":
      case "replan":
      case "rework":
      case "reply":
        out.push({ kind: "you", text: i.text || "" })
        break
      case "say": // the person's turn before the plan; said while a plan waited, it set that plan aside
        out.push({ kind: "you", text: i.text || "" })
        break
      case "start":
        out.push({ kind: "you", text: "别再问了，按现有的信息写计划" })
        break
      case "ask": // the planner's turn in the conversation: FreeHands speaking
        out.push({ kind: "say", markdown: i.text || "" })
        break
      case "approval": {
        const extra = [...(i.add || []).map((t) => `另外：${t}`), ...(i.edit || []).map((t) => `改成：${t}`),
          ...(i.drop || []).map((t) => `不要：${t}`)]
        out.push({ kind: "you", text: ["确认，开工", ...extra].join("\n") })
        break
      }
      case "answer":
        out.push({ kind: "you", text: [i.choice, i.text, i.check ? `另外检查：${i.check}` : ""].filter(Boolean).join("\n") })
        break
      case "accept":
        out.push({ kind: "you", text: i.text || "验收通过" })
        break
      case "plan":
        out.push({ kind: "say", markdown: i.summary || "（规划者没有写计划说明）" })
        if (i.voided) out.push({ kind: "line", text: "这版计划已作废，按你的意见重新规划。", tone: "muted" })
        break
      case "decision":
        out.push({ kind: "say", markdown: [i.question || "", i.detail || ""].filter(Boolean).join("\n\n") })
        break
      case "report":
        out.push({ kind: "line", text: "✓ 做完了", tone: "success" })
        out.push({ kind: "say", markdown: i.text || "" })
        break
      case "notice":
        out.push({ kind: "line", text: i.text || "", tone: "warning" })
        break
      // "working" is the status line, not part of the conversation
    }
  }
  return out
}

/** The input area: an editor, a list of choices, or (while FreeHands works) a status line. `custom`: the
 * person picked "自定义输入…" and writes their own words; esc goes back to the choices. */
export function inputOf(state: State, custom: boolean): Input {
  const c: Composer = state.composer
  const working = state.detail?.items.find((i) => i.kind === "working")
  switch (c.mode) {
    case "new":
      return { kind: "editor", action: "submit", placeholder: "说说你要做什么，比如「给导出接口加上按日期筛选」", back: false }
    case "talk":
      return { kind: "editor", action: "say", placeholder: "用你自己的话回答，几个问题可以一起答", back: false, start: c.can_start }
    case "approve":
      if (custom) return { kind: "editor", action: "say", placeholder: "哪里不同意、想补充什么，FreeHands 会按你的话重写计划", back: true }
      return { kind: "choice", question: "计划可以吗？", items: [{ label: "确认，开工", value: "approve" }, { label: CUSTOM, value: CUSTOM_VALUE }] }
    case "answer":
      if (custom && c.free) {
        return { kind: "editor", action: "answer", placeholder: "写下你的回答", decision: c.decision, back: true }
      }
      return {
        kind: "choice", question: "选一个：", decision: c.decision,
        items: [...c.options.map((label, n) => ({ label, value: String(n) })), ...(c.free ? [{ label: CUSTOM, value: CUSTOM_VALUE }] : [])],
      }
    case "accept":
      return { kind: "editor", action: "reply", placeholder: "满意的话说一声，这条需求就结束；想改哪里也直接写", back: false }
    case "done":
      return { kind: "status", text: c.status === "aborted" ? "这条需求已经终止" : "这条需求已经交付", tone: "muted", spinner: false }
    case "working":
    case "idle": {
      const status: Status = c.mode === "working"
        ? { kind: "status", text: working?.doing ? `正在${working.doing}` : "正在准备", tone: "muted", spinner: true, since: working?.started }
        : state.error ? { kind: "status", text: `停下了：${state.error}`, tone: "error", spinner: false }
        : { kind: "status", text: "等着开始", tone: "muted", spinner: false }
      // Before the plan (the planner reads the requirement, the reviewer scans the code) the person may still
      // speak: the box stays. Once the plan is approved it hides.
      if (state.detail?.requirement.status === "draft") {
        return { kind: "editor", action: "say", placeholder: "想补充什么可以直接说，FreeHands 会读到", back: false, start: !!c.can_start, status }
      }
      return status
    }
  }
}

export const isCustom = (value: string) => value === CUSTOM_VALUE

/** The words on the right of the key hints. */
export function statusOf(state: State): { text: string; tone: "muted" | "warning" | "success" } {
  const c = state.composer
  if (c.mode === "new") return { text: "新需求", tone: "muted" }
  if (c.mode === "talk") return { text: "等你回答", tone: "warning" }
  if (c.mode === "approve") return { text: "等你确认计划", tone: "warning" }
  if (c.mode === "answer") return { text: "停下来等你回答", tone: "warning" }
  if (c.mode === "accept") return { text: "等你验收", tone: "warning" }
  if (c.mode === "done") return c.status === "aborted" ? { text: "已终止", tone: "muted" } : { text: "已交付", tone: "success" }
  const status = state.detail?.requirement.status
  return { text: status === "draft" ? "规划中" : "开发中", tone: "muted" }
}

const WORDS: Record<string, string> = {
  draft: "规划中", talking: "等你回答", awaiting_approval: "等你确认计划", approved: "开发中", awaiting_acceptance: "等你验收",
  delivered: "已交付", aborted: "已终止",
}

export function requirementStatus(r: Requirement): string {
  if (r.waiting && r.status !== "awaiting_approval" && r.status !== "awaiting_acceptance") return "等你回答"
  return WORDS[r.status] || r.status
}

export function elapsed(since: number | undefined, now: number): string {
  if (!since) return ""
  const s = Math.max(0, Math.floor(now - since))
  if (s < 60) return `${s} 秒`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m} 分 ${s % 60} 秒`
  return `${Math.floor(m / 60)} 小时 ${m % 60} 分`
}

// --- the work log (ctrl+o): everything, agents included --------------------------------------------

const WHO: Record<string, string> = {
  human: "你", planner: "规划者", implementer: "实现者", reviewer: "验收者", researcher: "调研者", system: "系统",
}

function clock(ts: number): string {
  const d = new Date(ts * 1000)
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`
}

export function logLines(items: LogItem[]): { time: string; who: string; text: string; tone?: "muted" | "warning" | "error" | "success" }[] {
  return items.map((i) => {
    const who = WHO[i.who] || i.who
    const s = (k: string) => (typeof i[k] === "string" ? (i[k] as string) : "")
    let text: string
    let tone: "muted" | "warning" | "error" | "success" | undefined
    switch (i.kind) {
      case "requirement": text = `提出需求：${headline(s("text"), 60)}`; break
      case "plan": text = `计划的一部分：${s("title")}`; break
      case "approval": text = "确认了计划"; break
      case "replan": text = `把计划打回：${s("text")}`; break
      case "answer": text = `回答：${[s("choice"), s("text")].filter(Boolean).join("，")}`; break
      case "decision": text = `问你：${s("question")}`; tone = "warning"; break
      case "session": {
        const secs = typeof i.seconds === "number" ? Math.round(i.seconds as number) : 0
        text = `${i.agent}（${WHO[s("role")] || s("role")}）${s("purpose")}，${i.ok ? "结束" : "出错"}，${secs} 秒` +
          (s("error") ? `：${s("error")}` : "")
        tone = i.ok ? "muted" : "error"
        break
      }
      case "working": text = `${i.agent} 正在${s("purpose")}…`; tone = "muted"; break
      case "say": text = `${s("verb")}${s("text") ? "：" + s("text") : ""}`; break
      case "defect": text = `报缺陷${s("file") ? "（" + s("file") + "）" : ""}：${s("text")}`; tone = "warning"; break
      case "verify": text = `${i.passed ? "确认修好" : "没修好"}：${s("text")}`; break
      case "verdict": text = s("verdict") === "approve" ? "验收通过" : "要求修改"; tone = s("verdict") === "approve" ? "success" : "warning"; break
      case "ruling": text = `裁定（${s("verdict")}）：${s("text")}`; break
      case "report": text = "写好了交付说明"; tone = "success"; break
      case "accept": text = "验收通过"; tone = "success"; break
      case "rework": text = `打回：${s("text")}`; break
      case "reply": text = `回复交付：${s("text")}`; break
      case "refused": text = `被拒绝的操作 ${s("action")}：${s("reason")}`; tone = "error"; break
      case "system": text = s("text"); tone = "muted"; break
      default: text = s("text") || i.kind
    }
    return { time: clock(i.ts), who, text: text.replace(/\s*\n\s*/g, " "), tone }
  })
}
