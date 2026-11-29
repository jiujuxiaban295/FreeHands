// A small, safe subset of Markdown for what the models write to the person: paragraphs, headings,
// flat lists, fenced code, **bold** and `code`. This file only reads the text into blocks; it knows
// nothing of the screen. Nothing is ever parsed as HTML.

export type Span = { kind: "text" | "bold" | "code"; text: string }
export type Block =
  | { kind: "p" | "h"; spans: Span[] }
  | { kind: "ul" | "ol"; items: Span[][] }
  | { kind: "pre"; text: string }

function inline(text: string): Span[] {
  const spans: Span[] = []
  const pattern = /\*\*([^*]+)\*\*|`([^`]+)`/g
  let last = 0
  for (let m = pattern.exec(text); m; m = pattern.exec(text)) {
    if (m.index > last) spans.push({ kind: "text", text: text.slice(last, m.index) })
    spans.push(m[1] !== undefined ? { kind: "bold", text: m[1] } : { kind: "code", text: m[2] })
    last = m.index + m[0].length
  }
  if (last < text.length) spans.push({ kind: "text", text: text.slice(last) })
  return spans
}

const ITEM = /^\s*(?:[-*+]|(\d+)[.)])\s+(.*)$/

export function parse(source: string): Block[] {
  const blocks: Block[] = []
  const lines = (source || "").replace(/\r\n?/g, "\n").split("\n")
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) {
      i++
      continue
    }
    if (line.trim().startsWith("```")) {
      const body: string[] = []
      i++
      while (i < lines.length && !lines[i].trim().startsWith("```")) body.push(lines[i++])
      i++
      blocks.push({ kind: "pre", text: body.join("\n") })
      continue
    }
    const heading = /^#{1,6}\s+(.*)$/.exec(line)
    if (heading) {
      blocks.push({ kind: "h", spans: inline(heading[1]) })
      i++
      continue
    }
    const first = ITEM.exec(line)
    if (first) {
      const items: Span[][] = []
      while (i < lines.length && ITEM.test(lines[i])) items.push(inline(ITEM.exec(lines[i++])![2]))
      blocks.push({ kind: first[1] !== undefined ? "ol" : "ul", items })
      continue
    }
    const para: string[] = []
    while (i < lines.length && lines[i].trim() && !lines[i].trim().startsWith("```") && !/^#{1,6}\s+/.test(lines[i]) && !ITEM.test(lines[i])) {
      para.push(lines[i++])
    }
    blocks.push({ kind: "p", spans: inline(para.join("\n")) })
  }
  return blocks
}

const spansLength = (spans: Span[]) => spans.reduce((n, s) => n + s.text.length, 0)

/** How many characters a page has to type. */
export function textLength(source: string): number {
  return parse(source).reduce((n, b) => {
    if (b.kind === "pre") return n + b.text.length
    if ("items" in b) return n + b.items.reduce((m, it) => m + spansLength(it), 0)
    return n + spansLength(b.spans)
  }, 0)
}
