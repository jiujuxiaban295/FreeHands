import { ChevronLeft, ChevronRight } from "lucide-react"
import * as React from "react"

import { Button } from "@/components/ui/button"
import { clock, slipLabel, slipText } from "@/lib/format"
import { Markdown } from "@/lib/md"
import type { TalkItem } from "@/lib/types"

import { StatusChip } from "./StatusChip"

// The booklet, opened: everything said before the page now on the pad, oldest first, two pages to a
// spread. Leaves turn about the spine; a leaf's depth decides which lies on top, so no page ever
// cuts through another while it turns.

type Sheet = { kind: "cover" } | { kind: "blank" } | { kind: "item"; item: TalkItem; n: number }

function Tag({ left, time, children }: { left: React.ReactNode; time?: number; children?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-2 text-xs">
      {left}
      {children}
      <span className="flex-1" />
      {time !== undefined && <span className="font-mono text-muted-foreground">{clock(time)}</span>}
    </div>
  )
}

function Content({ sheet, title, total }: { sheet: Sheet; title: string; total: number }) {
  if (sheet.kind === "blank") return null
  if (sheet.kind === "cover") {
    return (
      <>
        <p className="text-xs text-muted-foreground">前面的对话 · 共 {total} 页</p>
        <p className="font-head text-xl leading-normal font-semibold">{title}</p>
        <p className="text-[13px] text-muted-foreground">你写的话都是原样存档的；FreeHands 说过的话按先后收在这里。</p>
      </>
    )
  }
  const { item } = sheet
  const quiet = "text-[13px] text-muted-foreground"
  const fh = <span className="text-sm font-semibold">FreeHands</span>
  let body: React.ReactNode
  if (item.who === "human") {
    body = (
      <>
        <Tag left={<span className="text-muted-foreground">{slipLabel(item)}</span>} time={item.ts} />
        <p className="break-words whitespace-pre-wrap">{slipText(item)}</p>
        {item.kind === "answer" && item.text && <p className="break-words whitespace-pre-wrap">{item.text}</p>}
        {item.kind === "answer" && item.check && <p className={quiet}>另外加一条要求：「{item.check}」</p>}
        {item.kind === "approval" && (
          <>
            {(item.add || []).map((t, i) => <p key={"a" + i} className={quiet}>另外要求：「{t}」</p>)}
            {(item.drop || []).map((t, i) => <p key={"d" + i} className={quiet}>不要：「{t}」</p>)}
            {(item.edit || []).map((t, i) => <p key={"e" + i} className={quiet}>改成：「{t}」</p>)}
          </>
        )}
      </>
    )
  } else if (item.kind === "plan") {
    body = (
      <>
        <Tag left={fh} time={item.ts} />
        <p className={quiet}>{item.voided ? "上一版打算（你不同意，已作废）" : "我打算这样做，你点头之后才开工："}</p>
        {item.summary ? <Markdown source={item.summary} /> : <p className={quiet}>（规划者没有写说明）</p>}
      </>
    )
  } else if (item.kind === "ask") {
    // FreeHands' turn in the conversation before the plan: shown like any question it asks
    const open = item.status === "open"
    body = (
      <>
        <Tag left={fh} time={item.ts}>
          <StatusChip label={open ? "等你回答" : "已回答"} tone={open ? "wait" : "mute"} />
        </Tag>
        <Markdown source={item.text || ""} />
      </>
    )
  } else if (item.kind === "decision") {
    const open = item.status === "open"
    // a question closed by the system when its requirement ended was never answered by the person
    const closed = !open && (item.choice || "").startsWith("closed:")
    body = (
      <>
        <Tag left={fh} time={item.ts}>
          <StatusChip label={open ? "等你回答" : closed ? "已关闭" : "已回答"} tone={open ? "wait" : "mute"} />
        </Tag>
        <Markdown source={item.question || ""} />
        {!open && <p className={quiet}>{closed ? "这个问题随需求结束而关闭，没有人回答。" : `你选了：${item.choice || ""}`}</p>}
      </>
    )
  } else if (item.kind === "report") {
    body = (
      <>
        <Tag left={fh} time={item.ts} />
        <p className={quiet}>做完了。下面是交付说明：</p>
        <Markdown source={item.text || ""} />
      </>
    )
  } else {
    body = (
      <>
        <Tag left={fh} time={item.ts} />
        <p>{item.text}</p>
      </>
    )
  }
  return (
    <>
      {body}
      <span className="mt-auto self-end pt-2 font-mono text-[11px] text-muted-foreground">{sheet.n}</span>
    </>
  )
}

export function BookletReader({ title, kept, onClose }: { title: string; kept: TalkItem[]; onClose: () => void }) {
  const sheets: Sheet[] = [{ kind: "cover" }, ...kept.map((item, i): Sheet => ({ kind: "item", item, n: i + 1 }))]
  if (sheets.length % 2) sheets.push({ kind: "blank" })
  const spreads = sheets.length / 2
  // opens on the most recent pages
  const [turned, setTurned] = React.useState(spreads - 1)
  const at = Math.min(turned, spreads - 1)

  React.useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight") setTurned((k) => Math.min(spreads - 1, k + 1))
      else if (e.key === "ArrowLeft") setTurned((k) => Math.max(0, k - 1))
      else if (e.key === "Escape") onClose()
    }
    window.addEventListener("keydown", key)
    return () => window.removeEventListener("keydown", key)
  }, [spreads, onClose])

  const show = (sheet: Sheet) => <Content sheet={sheet} title={title} total={kept.length} />
  const where = at === 0 ? "封面 · 第 1 页" : `第 ${2 * at}–${Math.min(2 * at + 1, kept.length)} 页`

  return (
    <div className="flex min-h-0 flex-1 flex-col items-center gap-7 overflow-y-auto px-6 pt-10 pb-8 sm:px-10">
      <div className="book">
        <div className="book-in">
          <span className="book-cover" />
          <section className="pp l book-base" aria-hidden={at !== 0}>
            {show(sheets[0])}
          </section>
          <section className="pp r book-base" aria-hidden={at !== spreads - 1}>
            {show(sheets[sheets.length - 1])}
          </section>
          {Array.from({ length: spreads - 1 }, (_, j) => (
            <div
              key={j}
              className="leaf"
              // a turned leaf has its depth mirrored, so the last one turned lies on top
              style={{ transform: `rotateY(${j < at ? -180 : 0}deg) translateZ(${spreads - j}px)` }}
            >
              <section className="pp r" aria-hidden={at !== j}>
                {show(sheets[2 * j + 1])}
              </section>
              <section className="pp l" aria-hidden={at !== j + 1}>
                {show(sheets[2 * j + 2])}
              </section>
            </div>
          ))}
          <span className="book-rings" aria-hidden="true">
            {Array.from({ length: 12 }, (_, i) => <i key={i} />)}
          </span>
        </div>
      </div>

      <div className="flex w-full max-w-[880px] flex-wrap items-center gap-3">
        <Button variant="outline" onClick={onClose}>
          合上小册子
        </Button>
        <span className="flex-1" />
        <span className="font-mono text-xs text-muted-foreground">
          {where} · 共 {kept.length} 页
        </span>
        <Button variant="outline" disabled={at === 0} onClick={() => setTurned(at - 1)}>
          <ChevronLeft aria-hidden="true" />
          上一页
        </Button>
        <Button variant="outline" disabled={at === spreads - 1} onClick={() => setTurned(at + 1)}>
          下一页
          <ChevronRight aria-hidden="true" />
        </Button>
      </div>
    </div>
  )
}
