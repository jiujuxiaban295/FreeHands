import * as React from "react"

import { clock, slipLabel, slipText, took } from "@/lib/format"
import { Markdown, textLength } from "@/lib/md"
import { isKept, type Page } from "@/lib/pages"
import type { TalkItem } from "@/lib/types"
import { Mascot } from "@/mascot/Mascot"
import type { AnimName } from "@/mascot/sprites"

import { StatusChip } from "./StatusChip"

// The typing desk. One page lies on the pad: the latest thing FreeHands has to say. The kangaroo
// sits on the pad's top edge and types it out. When a newer page arrives, the old one folds up into
// the booklet above; what the person writes goes into the booklet too, exactly as written.
//
// Only what arrives while the person is watching is animated. Opening a requirement shows its page
// as it stands, with nothing re-typed.

/** What can lie on the pad: a page of the conversation, the opening words, or a screen of its own. */
export type DeskPage =
  | Page
  | { key: string; kind: "intro" }
  | { key: string; kind: "custom"; content: React.ReactNode }

interface Props {
  /** Changes when a different requirement (or none) is shown; nothing animates across that. */
  session: string
  page: DeskPage
  kept: TalkItem[]
  working: boolean
  aborted: boolean
  dark: boolean
  onOpenBooklet: () => void
}

const TYPE_MS = 30

function bodyOf(page: DeskPage, now: number): string {
  if (page.kind === "plan") return page.item?.summary || ""
  if (page.kind === "decision") return page.item?.question || ""
  if (page.kind === "ask") return page.item?.text || ""
  if (page.kind === "report" || page.kind === "notice") return page.item?.text || ""
  if (page.kind === "stage") return `正在${page.item?.doing || "工作"}，已经 ${took(page.item?.started || now, now)}`
  return ""
}

function Lead({ item, children }: { item?: TalkItem; children?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-2 pr-52 max-[760px]:pr-36">
      <span className="font-semibold">FreeHands</span>
      {item && <span className="font-mono text-xs text-muted-foreground">{clock(item.ts)}</span>}
      {children}
    </div>
  )
}

function PageBody({ page, typed, now }: { page: DeskPage; typed: number | null; now: number }) {
  const limit = typed === null ? undefined : typed
  const lead = (text: string) => <span className="text-[13px] text-muted-foreground">{text}</span>

  if (page.kind === "custom") return <>{page.content}</>
  if (page.kind === "intro") {
    return (
      <div className="flex flex-col gap-3 pt-2">
        <h2 className="pr-52 font-head text-2xl font-semibold max-[760px]:pr-36">说说要做什么</h2>
        <div className="flex flex-col gap-2 text-muted-foreground">
          <p>你写的需求会原样存下来，不经过任何模型转述。FreeHands 会先用几句话告诉你打算怎么做，你点头之后才动手。</p>
          <p>之后它自己干活，做完给你一份交付说明。遇到需要你拿主意的事，才会停下来问你。</p>
        </div>
      </div>
    )
  }
  if (page.kind === "blank") {
    return page.note ? <p className="pt-2 text-muted-foreground">{page.note}</p> : null
  }
  const item = page.item
  if (page.kind === "stage") {
    const text = bodyOf(page, now)
    return (
      <>
        <Lead />
        <p className="text-muted-foreground">
          {limit === undefined ? text : text.slice(0, limit)}
          <span className="caret blink" aria-hidden="true" />
        </p>
      </>
    )
  }
  if (page.kind === "plan") {
    return (
      <>
        <Lead item={item}>{lead("我打算这样做，你点头之后才开工：")}</Lead>
        {item?.summary ? <Markdown source={item.summary} limit={limit} /> : <p className="text-muted-foreground">（规划者没有写说明）</p>}
      </>
    )
  }
  if (page.kind === "ask") {
    // Before the plan, FreeHands asks in the conversation: the same voice and look as a question asked later.
    return (
      <>
        <Lead item={item}>
          <StatusChip label="等你回答" tone="wait" />
        </Lead>
        <Markdown source={item?.text || ""} limit={limit} />
        {limit === undefined && (
          <p className="text-[13px] text-muted-foreground">在下面用你自己的话回答。不想再被问，就点「开始，别再问了」。</p>
        )}
      </>
    )
  }
  if (page.kind === "decision") {
    return (
      <>
        <Lead item={item}>
          <StatusChip label="等你回答" tone="wait" />
        </Lead>
        <Markdown source={item?.question || ""} limit={limit} />
        {limit === undefined && (
          <>
            <p className="text-[13px] text-muted-foreground">在下面选一个回答。</p>
            {item?.detail && (
              <details>
                <summary className="cursor-pointer text-[13px] text-muted-foreground">技术细节</summary>
                <pre className="pt-1.5 font-mono text-xs leading-relaxed whitespace-pre-wrap">{item.detail}</pre>
              </details>
            )}
          </>
        )}
      </>
    )
  }
  if (page.kind === "report") {
    return (
      <>
        <Lead item={item}>{lead("做完了。下面是交付说明：")}</Lead>
        <Markdown source={item?.text || ""} limit={limit} />
      </>
    )
  }
  // a problem that holds the work up, in plain words
  const text = item?.text || ""
  return (
    <>
      <Lead item={item} />
      <p>{limit === undefined ? text : text.slice(0, limit)}</p>
    </>
  )
}

function excerpt(item: TalkItem): { label: string; text: string } {
  if (item.who === "human") return { label: slipLabel(item), text: slipText(item) }
  const text = item.kind === "plan" ? item.summary : item.kind === "decision" ? item.question : item.text
  return { label: "FreeHands", text: (text || "").replace(/[#*`]/g, "").replace(/\s+/g, " ").slice(0, 80) }
}

export function Desk({ session, page, kept, working, aborted, dark, onOpenBooklet }: Props) {
  const [now, setNow] = React.useState(() => Date.now() / 1000)
  const [typed, setTyped] = React.useState<number | null>(null)
  const [leaving, setLeaving] = React.useState<{ page: DeskPage; mode: "flip" | "wipe"; id: number } | null>(null)
  const [once, setOnce] = React.useState<"flip" | "done" | null>(null)
  const [fly, setFly] = React.useState<{ text: string; id: number } | null>(null)
  const [stored, setStored] = React.useState(0)
  const seen = React.useRef<{ session: string; page: DeskPage } | null>(null)
  const seenKept = React.useRef<{ session: string; n: number } | null>(null)
  const sheet = React.useRef<HTMLElement>(null)

  // the stage line counts time by itself between the server's answers
  React.useEffect(() => {
    if (page.kind !== "stage") return
    const t = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(t)
  }, [page.kind])

  // a different page on the pad: the old one leaves, the new one is typed
  React.useEffect(() => {
    const before = seen.current
    seen.current = { session, page }
    if (!before || before.session !== session) {
      setTyped(null)
      setLeaving(null)
      setOnce(null)
      setFly(null)
      return
    }
    if (before.page.key === page.key) return
    const id = Date.now()
    const old = before.page
    const keep = old.kind !== "intro" && old.kind !== "custom" && isKept(old)
    const mode = keep ? "flip" : old.kind === "stage" ? "wipe" : null
    if (mode) {
      // the timer is left to run even if yet another page arrives: it only ever clears its own leaving page
      setLeaving({ page: old, mode, id })
      window.setTimeout(() => setLeaving((l) => (l && l.id === id ? null : l)), mode === "flip" ? 800 : 320)
    } else setLeaving(null)
    if (keep) {
      setOnce("flip")
      setStored((n) => n + 1)
    }
    const types = page.kind === "ask" || page.kind === "plan" || page.kind === "decision" || page.kind === "report" || page.kind === "notice" || page.kind === "stage"
    setTyped(types ? 0 : null)
    // the page object changes on every poll; only its key says "a different page"
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, page.key])

  // the person's own words go straight into the booklet
  React.useEffect(() => {
    const before = seenKept.current
    seenKept.current = { session, n: kept.length }
    if (!before || before.session !== session || kept.length <= before.n) return
    const last = kept[kept.length - 1]
    if (last && last.who === "human") {
      const id = Date.now()
      setFly({ text: slipText(last), id })
      setStored((n) => n + 1)
      window.setTimeout(() => setFly((f) => (f && f.id === id ? null : f)), 1300)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, kept.length])

  // typing: a few characters at a time, never longer than about six seconds for one page
  const total = page.kind === "ask" || page.kind === "plan" || page.kind === "decision" || page.kind === "report"
    ? textLength(bodyOf(page, now))
    : bodyOf(page, now).length
  React.useEffect(() => {
    if (typed === null) return
    if (typed >= total) {
      setTyped(null)
      if (page.kind === "report") setOnce("done")
      return
    }
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches
    const step = still ? total : Math.max(1, Math.ceil(total / 200))
    const wait = typed === 0 ? (leaving?.mode === "flip" ? 700 : 200) : TYPE_MS
    const t = window.setTimeout(() => setTyped((n) => (n === null ? null : n + step)), wait)
    return () => window.clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed, total, page.kind])

  // keep the line being typed in view
  React.useEffect(() => {
    if (typed !== null && sheet.current) sheet.current.scrollTop = sheet.current.scrollHeight
  }, [typed])

  const anim: AnimName =
    once === "flip" ? "flip"
    : typed !== null ? "typing"
    : once === "done" ? "done"
    : page.kind === "stage" ? "typing"
    : page.kind === "decision" || page.kind === "ask" ? "ask"
    : page.kind === "report" || page.kind === "custom" ? "rest"
    : page.kind === "blank" ? (aborted ? "rest" : working ? "typing" : "idle")
    : "idle"

  const last = kept[kept.length - 1]
  const top = last ? excerpt(last) : null

  return (
    // no min-h-0 here: the desk may not be squeezed below the pad's own minimum height
    <div className="relative flex flex-1 flex-col">
      <div className="relative h-[158px] shrink-0 max-[760px]:h-[124px]">
        {kept.length > 0 && top && (
          <button type="button" className="bk" onClick={onOpenBooklet} aria-label={`翻看前面的对话，共 ${kept.length} 页`}>
            <span className="bk-rib" />
            <span className="bk-cover" />
            <span className="bk-sh s3" />
            <span className="bk-sh s2" />
            <span key={"top" + stored} className={"bk-sh bk-top" + (stored ? " inked" : "")}>
              <span className="flex gap-2 text-xs leading-4 text-muted-foreground">
                <span className="flex-1 font-medium">前面的对话</span>
                <span className="font-mono">{kept.length} 页</span>
              </span>
              <span className="text-xs leading-4 text-muted-foreground">{top.label}</span>
              <span className="bk-ex">{top.text}</span>
            </span>
            {stored > 0 && <span key={"leaf" + stored} className="bk-sh bk-leaf" />}
            <span className="bk-rings" aria-hidden="true">
              <i /><i /><i /><i /><i /><i /><i />
            </span>
          </button>
        )}
      </div>

      <div className="pad">
        <span className="pad-under u2" />
        <span className="pad-under" />
        <section ref={sheet} className="pg" aria-live="polite">
          <PageBody page={page} typed={typed} now={now} />
        </section>
        {leaving && (
          <section key={leaving.id} className={"pg leaving " + leaving.mode} aria-hidden="true">
            <PageBody page={leaving.page} typed={null} now={now} />
          </section>
        )}
        <span className="pad-bind" />
        <div className="mascot">
          <Mascot anim={anim} dark={dark} onEnd={() => setOnce(null)} />
        </div>
      </div>

      {fly && (
        <div key={fly.id} className="fly" aria-hidden="true">
          {fly.text}
        </div>
      )}
    </div>
  )
}
