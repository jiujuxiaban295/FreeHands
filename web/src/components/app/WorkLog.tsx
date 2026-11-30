import * as React from "react"

import { Button } from "@/components/ui/button"
import { clock, LOG_TASK_STATUS, statusOf, tokens, took, type Tone } from "@/lib/format"
import type { LogItem } from "@/lib/types"
import { cn } from "@/lib/utils"

import { StatusChip } from "./StatusChip"

// The work log: which agent did what, in the order the store recorded it. This is the only place
// where role names, harness names, internal ids (T-1, C-2, D-1) and token counts are shown.
// Everything goes in as plain text; nothing here reads Markdown.

const ROLE: Record<string, { name: string; glyph: string; ink: string }> = {
  human: { name: "你", glyph: "你", ink: "text-muted-foreground" },
  freehands: { name: "FreeHands", glyph: "", ink: "text-[var(--ink-plan)]" },
  planner: { name: "规划者", glyph: "规", ink: "text-[var(--ink-plan)]" },
  implementer: { name: "实现者", glyph: "实", ink: "text-[var(--ink-impl)]" },
  reviewer: { name: "验收者", glyph: "验", ink: "text-[var(--ink-rev)]" },
  researcher: { name: "调研者", glyph: "调", ink: "text-[var(--ink-plan)]" },
  system: { name: "系统", glyph: "系", ink: "text-muted-foreground" },
}

const roleOf = (who: string) => ROLE[who] || ROLE.system

// --- reading the fields a kind carries ---------------------------------------------------------

const str = (v: unknown): string => (typeof v === "string" ? v : "")
const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0)
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : [])
const strs = (v: unknown): string[] => list(v).filter((x): x is string => typeof x === "string")
const rec = (v: unknown): Record<string, unknown> =>
  v !== null && typeof v === "object" ? (v as Record<string, unknown>) : {}

// --- small pieces ------------------------------------------------------------------------------

const META = "font-mono text-xs text-muted-foreground"
const TEXT = "whitespace-pre-wrap break-words"

/** An internal id (T-1, C-2, D-1), a file name or a hash. */
function Id({ children }: { children: React.ReactNode }) {
  return <span className={META}>{children}</span>
}

function Badges({ children }: { children: React.ReactNode }) {
  return <div className="flex flex-wrap gap-1.5">{children}</div>
}

function Badge({ label, tone, live = false }: { label: string; tone: Tone; live?: boolean }) {
  return (
    <StatusChip
      label={label}
      tone={tone}
      className={live ? "[&>span]:animate-pulse motion-reduce:[&>span]:animate-none" : undefined}
    />
  )
}

/** What a role did, in its own ink. */
function Verb({ who, children }: { who: string; children: React.ReactNode }) {
  return <span className={cn("font-semibold", roleOf(who).ink)}>{children}</span>
}

function Disc({ who, working = false }: { who: string; working?: boolean }) {
  const role = roleOf(who)
  return (
    <span
      aria-hidden="true"
      className={cn(
        "relative z-[1] flex size-6 shrink-0 items-center justify-center rounded-full border bg-muted text-xs leading-none font-semibold",
        role.ink,
        working && "animate-pulse motion-reduce:animate-none",
      )}
    >
      {role.glyph}
    </span>
  )
}

function Dot() {
  return (
    <span aria-hidden="true" className="relative z-[1] flex size-6 shrink-0 items-center justify-center">
      <span className="size-2 rounded-full bg-muted-foreground/50" />
    </span>
  )
}

/** One entry on the timeline: a marker on the left, the line down to the next entry, the content. */
function Row({ marker, last, children }: { marker: React.ReactNode; last: boolean; children: React.ReactNode }) {
  return (
    <li className={cn("relative flex gap-3", !last && "pb-5")}>
      {!last && <span aria-hidden="true" className="absolute top-6 bottom-0 left-[11px] w-0.5 bg-border" />}
      {marker}
      <div className="flex min-w-0 flex-1 flex-col gap-1 pt-0.5 text-[13px]">{children}</div>
    </li>
  )
}

/** The person's own words, exactly as stored. */
function Slip({ item, what, last, children }: { item: LogItem; what: string; last: boolean; children: React.ReactNode }) {
  return (
    <Row marker={<Disc who="human" />} last={last}>
      <div className="rounded-lg border bg-muted px-3 py-2">
        <div className="flex items-baseline justify-between gap-3 text-xs text-muted-foreground">
          <span>{what}</span>
          <span className="font-mono text-xs" title="原样存档的时间">
            {clock(item.ts)}
          </span>
        </div>
        <div className="mt-1 flex flex-col gap-1">{children}</div>
      </div>
    </Row>
  )
}

/** Something a role did: who, with which harness, on which task, when. */
function Turn({ item, last, children }: { item: LogItem; last: boolean; children: React.ReactNode }) {
  const role = roleOf(item.who)
  return (
    <Row marker={<Disc who={item.who} working={item.kind === "working"} />} last={last}>
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="font-medium">{role.name}</span>
        {item.agent ? <span className={META}>{item.agent}</span> : null}
        {item.task ? <span className={META}>{item.task}</span> : null}
        <span className={META}>{clock(item.ts)}</span>
      </div>
      {children}
    </Row>
  )
}

/** The system: one quiet line. */
function Sys({ last, children }: { last: boolean; children: React.ReactNode }) {
  return (
    <Row marker={<Dot />} last={last}>
      <div className="flex flex-col gap-1 text-muted-foreground">{children}</div>
    </Row>
  )
}

// --- the plan: the work log's copy of a part, read-only ----------------------------------------

function Plan({ item }: { item: LogItem }) {
  const task = str(item.task)
  const files = strs(item.files)
  const checks = list(item.checks).map(rec)
  return (
    <div className="rounded-lg border bg-card px-3 py-2.5" data-plan={task}>
      <h3 className="font-head text-sm font-semibold">
        <Id>{task}</Id> {str(item.title)}
      </h3>
      <ul className="mt-2 flex flex-wrap gap-1.5" aria-label="这个任务负责的文件">
        {files.map((f, i) => (
          <li key={i} className="rounded-sm bg-muted px-2 py-0.5 font-mono text-xs break-all text-muted-foreground">
            {f}
          </li>
        ))}
      </ul>
      <details className="mt-2">
        <summary className="cursor-pointer text-xs text-muted-foreground">任务说明</summary>
        <p className={cn("mt-1.5 text-xs text-muted-foreground", TEXT)}>{str(item.spec)}</p>
      </details>
      <ol className="mt-2.5 flex flex-col" aria-label="检查项">
        {checks.map((c, i) => {
          const dropped = c.status === "dropped"
          return (
            <li key={str(c.id) || i} className="grid grid-cols-[3rem_minmax(0,1fr)] items-start gap-2 border-t py-1.5">
              <span className="pt-px">
                <Id>{str(c.id)}</Id>
              </span>
              <span className={cn("break-words", dropped && "text-muted-foreground line-through")}>
                {str(c.text)}
                {c.source === "human" ? <span className="text-xs text-muted-foreground">{"  你写的"}</span> : null}
              </span>
            </li>
          )
        })}
      </ol>
    </div>
  )
}

// --- an agent at work: the one line that keeps counting -----------------------------------------

function workingText(item: LogItem, now: number): string {
  const elapsed = took(num(item.started), now)
  const doing = str(item.doing)
  if (doing) return `正在${doing}，已经 ${elapsed}`
  return `${item.agent ?? ""} 正在${str(item.purpose)}${item.task ? " " + item.task : ""}，已 ${elapsed}`
}

function Working({ item }: { item: LogItem }) {
  const [now, setNow] = React.useState(() => Date.now() / 1000)
  React.useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(timer)
  }, [])
  return <p className="text-muted-foreground">{workingText(item, now)}</p>
}

// --- one entry, by kind ------------------------------------------------------------------------

function Item({ item, last }: { item: LogItem; last: boolean }) {
  switch (item.kind) {
    case "requirement":
      return (
        <Slip item={item} what="需求，原样存档" last={last}>
          <p className={TEXT}>{str(item.text)}</p>
        </Slip>
      )
    case "replan":
      return (
        <Slip item={item} what="要求重做计划的理由，原样存档" last={last}>
          <p className={TEXT}>{str(item.text)}</p>
        </Slip>
      )
    case "approval": {
      const drop = strs(item.drop)
      const edit = Object.entries(rec(item.edit))
      const add = strs(item.add)
      const changed = drop.length + edit.length + add.length > 0
      return (
        <Slip item={item} what="确认计划" last={last}>
          <p className={TEXT}>{changed ? "确认，并做了这些修改：" : "确认，不做修改。"}</p>
          {changed ? (
            <ul className="flex list-disc flex-col gap-0.5 pl-4 text-xs text-muted-foreground">
              {drop.map((c, i) => (
                <li key={`drop-${i}`}>
                  删掉 <Id>{c}</Id>
                </li>
              ))}
              {edit.map(([c, t], i) => (
                <li key={`edit-${i}`} className="break-words">
                  改写 <Id>{c}</Id>
                  {`：${typeof t === "string" ? t : String(t)}`}
                </li>
              ))}
              {add.map((t, i) => (
                <li key={`add-${i}`} className="break-words">{`追加检查项：${t}`}</li>
              ))}
            </ul>
          ) : null}
        </Slip>
      )
    }
    case "answer": {
      const text = str(item.text)
      const check = str(item.check)
      const checkId = str(item.check_id)
      return (
        <Slip item={item} what={`回答 ${str(item.decision)}`} last={last}>
          <p className={TEXT}>{`选择：${str(item.choice)}`}</p>
          {text ? <p className={TEXT}>{text}</p> : null}
          {check ? (
            <p className="text-xs break-words text-muted-foreground">
              追加检查项 {checkId ? <Id>{checkId}</Id> : null}
              {`：${check}`}
            </p>
          ) : null}
        </Slip>
      )
    }
    case "plan": {
      const [label, tone] = statusOf(LOG_TASK_STATUS, str(item.task_status))
      return (
        <Turn item={item} last={last}>
          <Badges>
            <Badge label={label} tone={tone} live={tone === "act"} />
          </Badges>
          <p>拆好了计划，确认后才会开工。</p>
          <Plan item={item} />
        </Turn>
      )
    }
    case "say": {
      const text = str(item.text)
      return (
        <Turn item={item} last={last}>
          <p>
            <Verb who={item.who}>{str(item.verb)}</Verb>
            {text ? "：" : ""}
          </p>
          {text ? <p className={TEXT}>{text}</p> : null}
        </Turn>
      )
    }
    case "defect": {
      const checkText = str(item.check_text)
      return (
        <Turn item={item} last={last}>
          <Badges>
            <Badge label="缺陷" tone="bad" />
          </Badges>
          <div className="flex flex-col gap-1 rounded-md border border-bad-bd bg-bad-bg px-3 py-2.5">
            <p className="flex flex-wrap items-baseline gap-2">
              <Verb who={item.who}>缺陷</Verb>
              <Id>{str(item.defect)}</Id>
              <Id>{str(item.file)}</Id>
            </p>
            <p className="text-xs break-words text-bad">
              违反 <Id>{str(item.check)}</Id>
              {checkText ? <span className="text-foreground">{`「${checkText}」`}</span> : null}
            </p>
            <p className={TEXT}>{str(item.text)}</p>
          </div>
        </Turn>
      )
    }
    case "verify": {
      const passed = Boolean(item.passed)
      const text = str(item.text)
      return (
        <Turn item={item} last={last}>
          <Badges>
            <Badge label={passed ? "复验通过" : "复验没通过"} tone={passed ? "done" : "bad"} />
          </Badges>
          <p>
            <Id>{str(item.defect)}</Id>
            {passed ? (
              <span className="font-semibold text-done">{" 复验通过"}</span>
            ) : (
              <Verb who={item.who}>{" 复验没通过"}</Verb>
            )}
          </p>
          {text ? <p className={TEXT}>{text}</p> : null}
        </Turn>
      )
    }
    case "verdict": {
      const approve = item.verdict === "approve"
      return (
        <Turn item={item} last={last}>
          <Badges>
            <Badge label={approve ? "验收通过" : "要求修改"} tone={approve ? "done" : "bad"} />
          </Badges>
          {approve ? (
            <p className="font-semibold text-done">验收通过</p>
          ) : (
            <p>
              <Verb who={item.who}>要求修改</Verb>：
              {strs(item.open).map((d, i) => (
                <React.Fragment key={i}>
                  {i ? "、" : ""}
                  <Id>{d}</Id>
                </React.Fragment>
              ))}
            </p>
          )}
        </Turn>
      )
    }
    case "ruling": {
      const quote = str(item.quote)
      return (
        <Turn item={item} last={last}>
          <p>
            <Verb who={item.who}>{item.verdict === "uphold" ? "维持" : "驳回"}</Verb> <Id>{str(item.defect)}</Id>
          </p>
          <p className={TEXT}>{str(item.text)}</p>
          {quote ? (
            <blockquote className="rounded-md border-l-0 bg-muted px-3 py-2 break-words">
              <span className="text-xs text-muted-foreground">依据的原话：</span>
              <span>{`「${quote}」`}</span>
            </blockquote>
          ) : null}
        </Turn>
      )
    }
    case "report":
      return (
        <Turn item={item} last={last}>
          <Badges>
            <Badge label="交付报告" tone="done" />
          </Badges>
          <p>交付报告</p>
          <div className={cn("rounded-lg border bg-card px-3 py-2.5", TEXT)}>{str(item.text)}</div>
        </Turn>
      )
    case "decision": {
      const open = item.status === "open"
      const detail = str(item.detail)
      return (
        <Turn item={item} last={last}>
          <Badges>
            <Badge label={open ? "等你回答" : "已回答"} tone={open ? "wait" : "mute"} />
          </Badges>
          <div
            className={cn(
              "flex flex-col gap-1 rounded-md border px-3 py-2.5",
              open ? "border-wait-bd bg-wait-bg" : "bg-card",
            )}
          >
            <p>
              <Id>{str(item.decision)}</Id>
              {open ? " 需要你决定" : " 已回答"}
            </p>
            <p className={TEXT}>{str(item.question)}</p>
            {open ? (
              <p className="text-muted-foreground">在下面选一个回答。</p>
            ) : (
              <ol className="flex list-decimal flex-col gap-0.5 pl-5">
                {strs(item.options).map((o, i) => (
                  <li key={i} className={cn("break-words", o === item.choice && "font-semibold text-wait")}>
                    {o}
                  </li>
                ))}
              </ol>
            )}
            {detail ? <pre className={cn("font-mono text-xs text-muted-foreground", TEXT)}>{detail}</pre> : null}
          </div>
        </Turn>
      )
    }
    case "working":
      return (
        <Turn item={item} last={last}>
          <Working item={item} />
        </Turn>
      )
    case "session": {
      const ok = Boolean(item.ok)
      const stall = !item.progressed
      const cached = num(item.tokens_cached)
      const line =
        `${ROLE[str(item.role)]?.name || ""} ${item.agent ?? ""} ${str(item.purpose)}结束，用时 ${Math.round(num(item.seconds))} 秒，输入 ${tokens(num(item.tokens_in))} token` +
        (cached ? `（缓存 ${tokens(cached)}）` : "") +
        `，输出 ${tokens(num(item.tokens_out))}` +
        (stall ? "。没有推动状态" : "") +
        (ok ? "" : "。会话不正常")
      const finalText = str(item.final_text)
      const error = str(item.error)
      const more = [finalText && `最后说：\n${finalText}`, error && `说明：${error}`].filter(Boolean).join("\n\n")
      const [label, tone]: [string, Tone] = ok ? (stall ? ["没有进展", "wait"] : ["已完成", "done"]) : ["会话出错", "bad"]
      return (
        <Sys last={last}>
          <Badges>
            <Badge label={label} tone={tone} />
          </Badges>
          {more ? (
            <details>
              <summary className="cursor-pointer break-words">{line}</summary>
              <pre className={cn("mt-1.5 rounded-md bg-muted px-3 py-2 font-sans text-xs text-foreground", TEXT)}>
                {more}
              </pre>
            </details>
          ) : (
            <span className="break-words">{line}</span>
          )}
        </Sys>
      )
    }
    case "refused":
      return (
        <Sys last={last}>
          <Badges>
            <Badge label="规则拒绝" tone="bad" />
          </Badges>
          <span className="break-words">
            {`${ROLE[item.who]?.name || item.who} ${item.agent ?? ""} 的 ${str(item.action)} 被规则拒绝：${str(item.reason)}`}
          </span>
        </Sys>
      )
    default:
      return (
        <Sys last={last}>
          <span className="break-words">{str(item.text) || item.kind}</span>
        </Sys>
      )
  }
}

// --- the panel ---------------------------------------------------------------------------------

export function WorkLog({ items, onClose }: { items: LogItem[] | null; onClose: () => void }) {
  const scroller = React.useRef<HTMLDivElement>(null)
  // Whether the list was within 80px of its end the last time the person (or a disclosure) moved it.
  const stick = React.useRef(true)

  React.useEffect(() => {
    const el = scroller.current
    if (!el) return
    const measure = () => {
      stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
    }
    el.addEventListener("scroll", measure, { passive: true })
    // "toggle" does not bubble: listen on the way down, so opening a long note is not mistaken
    // for still being at the end.
    el.addEventListener("toggle", measure, true)
    return () => {
      el.removeEventListener("scroll", measure)
      el.removeEventListener("toggle", measure, true)
    }
  }, [])

  const count = items ? items.length : -1
  const lastId = items && items.length ? items[items.length - 1].id : ""
  React.useLayoutEffect(() => {
    const el = scroller.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [count, lastId])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 border-b px-4">
        <h2 className="font-head text-base font-semibold">工作记录</h2>
        <span className="font-mono text-xs text-muted-foreground">{items ? `${items.length} 条记录` : ""}</span>
        <span className="flex-1" />
        <Button type="button" variant="ghost" size="sm" aria-label="关闭工作记录" onClick={onClose}>
          关闭
        </Button>
      </header>
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto p-4">
        {items === null ? (
          <p className="text-[13px] text-muted-foreground">正在读取工作记录…</p>
        ) : items.length === 0 ? (
          <p className="text-[13px] text-muted-foreground">还没有记录。</p>
        ) : (
          <ol className="flex flex-col">
            {items.map((item, i) => (
              <Item key={item.id} item={item} last={i === items.length - 1} />
            ))}
          </ol>
        )}
      </div>
    </div>
  )
}
