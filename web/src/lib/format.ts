import type { ReqStatus, ReqSummary, TalkItem } from "./types"

export type Tone = "wait" | "act" | "done" | "bad" | "mute"

const REQ_STATUS: Record<ReqStatus, [string, Tone]> = {
  draft: ["规划中", "act"],
  talking: ["等你回答", "wait"],
  awaiting_approval: ["等你确认计划", "wait"],
  approved: ["进行中", "act"],
  awaiting_acceptance: ["等你验收", "wait"],
  delivered: ["已交付", "done"],
  aborted: ["已终止", "bad"],
}

// The main view names the stage only: no parts, no rounds.
const TASK_STATUS: Record<string, [string, Tone]> = {
  todo: ["待开始", "mute"],
  in_progress: ["正在写代码", "act"],
  in_review: ["正在检查", "act"],
  rework: ["正在写代码", "act"],
  accepted: ["正在合并", "act"],
  merged: ["正在写交付说明", "act"],
  intake: ["正在看你说的问题", "act"],
  escalated: ["等你回答", "wait"],
  aborted: ["已终止", "bad"],
  developed: ["写好了", "done"],
  void: ["已作废", "mute"],
}

// The work log may say more.
export const LOG_TASK_STATUS: Record<string, [string, Tone]> = {
  ...TASK_STATUS,
  rework: ["正在修改", "act"],
  merged: ["已合并", "done"],
  developed: ["已写好", "done"],
}

export function statusOf(table: Record<string, [string, Tone]>, status: string | undefined): [string, Tone] {
  return table[status || ""] || [status || "", "mute"]
}

/** The one status a requirement shows, in the list and in the header. */
export function requirementChip(r: ReqSummary): [string, Tone] {
  if (r.waiting)
    return [r.status === "awaiting_approval" ? "等你确认计划" : r.status === "awaiting_acceptance" ? "等你验收" : "等你回答", "wait"]
  if (r.status === "approved" && r.task) return statusOf(TASK_STATUS, r.task.status)
  return REQ_STATUS[r.status] || [r.status, "mute"]
}

export function clock(ts: number): string {
  return new Date(ts * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })
}

export function tokens(n: number): string {
  if (n >= 10000) return (n / 10000).toFixed(1) + " 万"
  if (n >= 1000) return (n / 1000).toFixed(1) + " 千"
  return String(n)
}

export function took(started: number, now: number = Date.now() / 1000): string {
  const s = Math.max(0, Math.round(now - started))
  return s < 90 ? `${s} 秒` : `${Math.round(s / 60)} 分钟`
}

/** The first line of a requirement, short enough for a header. */
export function headline(text: string): string {
  const first = (text.split("\n").find((l) => l.trim()) || "").trim()
  return first.length > 48 ? first.slice(0, 48) + "…" : first
}

/** What the person's stored words are filed as, and the words themselves in one line. */
export function slipLabel(item: TalkItem): string {
  if (item.kind === "requirement") return "你的需求 · 原样存档"
  if (item.kind === "replan") return "要求重做计划，理由原样存档"
  if (item.kind === "say") return item.objects ? "不同意这份计划，原话存档" : "你说的话 · 原样存档"
  if (item.kind === "start") return "你说：开始"
  if (item.kind === "approval") return "确认计划"
  if (item.kind === "accept") return "验收通过"
  if (item.kind === "rework") return "打回去改，原话存档"
  return "你的回答 · 原样存档"
}

export function slipText(item: TalkItem): string {
  if (item.kind === "approval") return "确认，开工。"
  if (item.kind === "accept") return item.text || "可以。"
  if (item.kind === "answer") return item.choice || ""
  if (item.kind === "start") return "别再问了，用现有的信息写计划。"
  return item.text || ""
}
