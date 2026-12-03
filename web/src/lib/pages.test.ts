import { describe, expect, it } from "vitest"

import { deskOf, isKept } from "./pages"
import type { Detail, TalkItem } from "./types"

let n = 0
const item = (kind: TalkItem["kind"], more: Partial<TalkItem> = {}): TalkItem => ({
  id: "e" + ++n,
  ts: n,
  order: n,
  kind,
  who:
    kind === "requirement" || kind === "approval" || kind === "answer" || kind === "replan" || kind === "say" || kind === "start"
      ? "human"
      : "freehands",
  ...more,
})
const detail = (status: Detail["requirement"]["status"], items: TalkItem[], composer: Detail["composer"]): Detail => ({
  requirement: { id: "R-1", text: "x", status },
  items,
  log: null,
  composer,
  running: false,
})

describe("what lies on the pad", () => {
  it("is the plan while it waits for approval, with the requirement kept in the booklet", () => {
    const req = item("requirement", { text: "do it" })
    const plan = item("plan", { summary: "the plan" })
    const desk = deskOf(detail("awaiting_approval", [req, plan], { mode: "approve" }))
    expect(desk.page.kind).toBe("plan")
    expect(desk.page.key).toBe(plan.id)
    expect(desk.kept).toEqual([req])
  })

  it("skips a plan the person sent back, and keeps it in the booklet", () => {
    const old = item("plan", { summary: "first", voided: true })
    const again = item("replan", { text: "no" })
    const plan = item("plan", { summary: "second" })
    const desk = deskOf(detail("awaiting_approval", [item("requirement"), old, again, plan], { mode: "approve" }))
    expect(desk.page.item).toBe(plan)
    expect(desk.kept).toContain(old)
  })

  it("is the open question the composer answers, even while other work goes on", () => {
    const first = item("decision", { decision: "Q-1", status: "open", question: "a?" })
    const second = item("decision", { decision: "Q-2", status: "open", question: "b?" })
    const live = item("working", { doing: "写代码", started: 1 })
    const desk = deskOf(detail("approved", [item("requirement"), first, second, live], { mode: "answer", decision: "Q-2" }))
    expect(desk.page.kind).toBe("decision")
    expect(desk.page.item).toBe(second)
    expect(desk.kept).toContain(first)
    expect(desk.kept).not.toContain(live)
  })

  it("is one stage line while FreeHands works, and the approved plan is kept", () => {
    const plan = item("plan", { summary: "p" })
    const ok = item("approval")
    const live = item("working", { doing: "写代码", started: 5 })
    const desk = deskOf(detail("approved", [item("requirement"), plan, ok, live], { mode: "working" }))
    expect(desk.page.kind).toBe("stage")
    expect(desk.page.key).toBe("stage")
    expect(desk.kept).toEqual(expect.arrayContaining([plan, ok]))
  })

  it("is the report once delivered", () => {
    const report = item("report", { text: "done" })
    const desk = deskOf(detail("delivered", [item("requirement"), item("plan"), item("approval"), report], { mode: "done", status: "delivered" }))
    expect(desk.page.item).toBe(report)
  })

  it("is the problem that holds the work up, when that is the last thing said", () => {
    const notice = item("notice", { text: "额度用完了。" })
    const desk = deskOf(detail("approved", [item("requirement"), item("plan"), item("approval"), notice], { mode: "idle" }))
    expect(desk.page.kind).toBe("notice")
  })

  it("is blank, with a plain line, after the requirement was ended", () => {
    const desk = deskOf(detail("aborted", [item("requirement"), item("plan")], { mode: "done", status: "aborted" }))
    expect(desk.page.kind).toBe("blank")
    expect(desk.page.note).toBe("这个需求已终止。")
    expect(desk.kept).toHaveLength(2)
  })

  it("puts a question before the answer to it in the booklet", () => {
    const req = item("requirement")
    const answer = item("answer", { choice: "ValueError", ts: 30 })
    // the server orders the question after the answer that was logged next
    const question = item("decision", { decision: "Q-1", status: "answered", choice: "ValueError", question: "which?", ts: 20 })
    const plan = item("plan", { summary: "p" })
    const desk = deskOf(detail("awaiting_approval", [req, answer, question, plan], { mode: "approve" }))
    expect(desk.kept).toEqual([req, question, answer])
  })

  // the conversation before the plan (design 5.13)
  it("is what FreeHands asked, while it is the person's turn in the conversation", () => {
    const req = item("requirement", { text: "do it" })
    const first = item("ask", { text: "from 1 or from 0?", status: "answered" })
    const said = item("say", { text: "from 1" })
    const second = item("ask", { text: "and on bad input?", status: "open" })
    const desk = deskOf(detail("talking", [req, first, said, second], { mode: "talk", can_start: true }))
    expect(desk.page.kind).toBe("ask")
    expect(desk.page.item).toBe(second)
    expect(desk.kept).toEqual([req, first, said])
  })

  it("keeps both voices of the conversation in the booklet once the plan is shown", () => {
    const ask = item("ask", { text: "which?", status: "answered" })
    const said = item("say", { text: "this one" })
    const start = item("start")
    const plan = item("plan", { summary: "p" })
    const desk = deskOf(detail("awaiting_approval", [item("requirement"), ask, said, start, plan], { mode: "approve" }))
    expect(desk.page.item).toBe(plan)
    expect(desk.kept).toEqual(expect.arrayContaining([ask, said, start]))
    expect(desk.kept.filter((i) => i.who === "human")).toHaveLength(3)
  })

  it("skips a plan the person did not agree with, and shows the one made after they spoke", () => {
    const old = item("plan", { summary: "first", voided: true })
    const no = item("say", { text: "not like that", objects: true })
    const plan = item("plan", { summary: "second" })
    const desk = deskOf(detail("awaiting_approval", [item("requirement"), old, no, plan], { mode: "approve" }))
    expect(desk.page.item).toBe(plan)
    expect(desk.kept).toEqual(expect.arrayContaining([old, no]))
  })

  it("is the stage line while FreeHands reads what the person said, not the question already answered", () => {
    const ask = item("ask", { text: "which?", status: "answered" })
    const said = item("say", { text: "this one" })
    const live = item("working", { doing: "读你说的话", started: 3 })
    const desk = deskOf(detail("draft", [item("requirement"), ask, said, live], { mode: "working", can_start: true }))
    expect(desk.page.kind).toBe("stage")
    expect(desk.kept).toEqual(expect.arrayContaining([ask, said]))
  })

  it("keeps messages, not stage lines, when a page is replaced", () => {
    expect(isKept({ key: "a", kind: "ask" })).toBe(true)
    expect(isKept({ key: "a", kind: "plan" })).toBe(true)
    expect(isKept({ key: "a", kind: "report" })).toBe(true)
    expect(isKept({ key: "stage", kind: "stage" })).toBe(false)
    expect(isKept({ key: "blank", kind: "blank" })).toBe(false)
  })
})
