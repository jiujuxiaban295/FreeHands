import type { Detail, TalkItem } from "./types"

// The desk shows one page: the latest thing FreeHands has to say to the person. Everything said
// before it, by either side, is kept in the booklet. This file decides which is which; it knows
// nothing about the screen, so it can be tested with plain data.

export type PageKind = "ask" | "plan" | "decision" | "report" | "notice" | "stage" | "blank"

export interface Page {
  /** Changes exactly when a different page should be on the pad. */
  key: string
  kind: PageKind
  item?: TalkItem
  /** Short plain line for a blank page. */
  note?: string
}

export interface DeskState {
  page: Page
  /** What the booklet holds, oldest first. */
  kept: TalkItem[]
}

/** A page FreeHands wrote for the person is kept when it is replaced; a stage line is not a message. */
export function isKept(page: Page): boolean {
  return page.kind === "ask" || page.kind === "plan" || page.kind === "decision" || page.kind === "report" || page.kind === "notice"
}

/** The server files a question right after the next thing logged, which for a question asked on its
 *  own is the person's answer to it. Read in a booklet, the question comes first. */
function questionsFirst(items: TalkItem[]): TalkItem[] {
  const out = [...items]
  for (let i = 0; i + 1 < out.length; i++) {
    const answer = out[i]
    const question = out[i + 1]
    if (answer.kind === "answer" && question.kind === "decision" && question.status !== "open" &&
        question.choice === answer.choice && question.ts <= answer.ts) {
      out[i] = question
      out[i + 1] = answer
    }
  }
  return out
}

export function deskOf(detail: Detail): DeskState {
  const said = questionsFirst(detail.items.filter((i) => i.kind !== "working"))
  const working = detail.items.find((i) => i.kind === "working")
  const status = detail.requirement.status
  let page: Page | null = null

  // 1. a question waits on the person: the one the composer answers
  const open = said.filter((i) => i.kind === "decision" && i.status === "open")
  const asked = open.find((i) => i.decision === detail.composer.decision) || open[0]
  if (asked) page = { key: asked.id, kind: "decision", item: asked }

  // 1b. before the plan, FreeHands asked and it is the person's turn in the conversation
  if (!page && status === "talking") {
    const ask = [...said].reverse().find((i) => i.kind === "ask")
    if (ask) page = { key: ask.id, kind: "ask", item: ask }
  }

  // 2. a plan waits for approval
  if (!page && status === "awaiting_approval") {
    const plan = [...said].reverse().find((i) => i.kind === "plan" && !i.voided)
    if (plan) page = { key: plan.id, kind: "plan", item: plan }
  }

  // 3. work is going on: one line naming the stage
  if (!page && working) page = { key: "stage", kind: "stage", item: working }

  // 4. delivered (or delivered and waiting for the person to accept it): the report
  if (!page && (status === "delivered" || status === "awaiting_acceptance")) {
    const report = [...said].reverse().find((i) => i.kind === "report")
    if (report) page = { key: report.id, kind: "report", item: report }
  }

  // 5. a problem that holds the work up, said after the person last spoke
  if (!page && status !== "delivered" && status !== "aborted") {
    const last = said[said.length - 1]
    if (last && last.kind === "notice") page = { key: last.id, kind: "notice", item: last }
  }

  if (!page) page = { key: "blank", kind: "blank", note: status === "aborted" ? "这个需求已终止。" : undefined }

  const shown = page.item
  return { page, kept: said.filter((i) => i !== shown) }
}
