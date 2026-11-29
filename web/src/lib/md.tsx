import * as React from "react"

import { parse, type Span } from "./mdparse"

export { textLength } from "./mdparse"

// Shows the blocks of mdparse as React text nodes. `limit` shows only the first N characters,
// which is how a page gets typed out.

export function Markdown({ source, limit, className }: { source: string; limit?: number; className?: string }) {
  const blocks = React.useMemo(() => parse(source), [source])
  let left = limit === undefined ? Infinity : limit
  const typing = limit !== undefined
  let caretPlaced = false

  // Takes up to `left` characters from the spans; the caret goes after the last one shown.
  const take = (spans: Span[], key: string) => {
    const out: React.ReactNode[] = []
    spans.forEach((s, n) => {
      if (left <= 0) return
      const text = s.text.slice(0, left)
      left -= text.length
      const k = key + n
      if (s.kind === "bold") out.push(<strong key={k}>{text}</strong>)
      else if (s.kind === "code") out.push(<code key={k}>{text}</code>)
      else out.push(<React.Fragment key={k}>{text}</React.Fragment>)
    })
    if (typing && left <= 0 && !caretPlaced) {
      caretPlaced = true
      out.push(<span key={key + "caret"} className="caret" aria-hidden="true" />)
    }
    return out
  }

  const nodes: React.ReactNode[] = []
  blocks.forEach((b, n) => {
    if (left <= 0) return
    if (b.kind === "pre") {
      const text = b.text.slice(0, left)
      left -= text.length
      nodes.push(<pre key={n}>{text}</pre>)
    } else if ("items" in b) {
      const items: React.ReactNode[] = []
      b.items.forEach((it, m) => {
        if (left > 0) items.push(<li key={m}>{take(it, `${n}-${m}-`)}</li>)
      })
      nodes.push(b.kind === "ul" ? <ul key={n}>{items}</ul> : <ol key={n}>{items}</ol>)
    } else {
      nodes.push(
        <p key={n} className={b.kind === "h" ? "md-h" : undefined}>
          {take(b.spans, `${n}-`)}
        </p>
      )
    }
  })
  return <div className={"prose-fh" + (className ? " " + className : "")}>{nodes}</div>
}
