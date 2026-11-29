import { describe, expect, it } from "vitest"

import { parse, textLength } from "./mdparse"

describe("the Markdown subset", () => {
  it("reads paragraphs, headings, lists and code", () => {
    const blocks = parse("做完之后会有一个新函数。\n\n## 需要你确认的\n- 每页最多 **100** 条\n- 用 `cursor`\n\n```py\nx = 1\n```")
    expect(blocks.map((b) => b.kind)).toEqual(["p", "h", "ul", "pre"])
    expect(blocks[2]).toMatchObject({ items: [[{ kind: "text" }, { kind: "bold", text: "100" }, { kind: "text" }], [{ kind: "text" }, { kind: "code", text: "cursor" }]] })
    expect(blocks[3]).toMatchObject({ text: "x = 1" })
  })

  it("tells a numbered list from a bulleted one", () => {
    expect(parse("1. a\n2. b")[0].kind).toBe("ol")
    expect(parse("* a\n* b")[0].kind).toBe("ul")
  })

  it("keeps anything that looks like HTML as plain text", () => {
    const [p] = parse('<img src=x onerror="alert(1)"> <b>hi</b>')
    expect(p).toMatchObject({ kind: "p", spans: [{ kind: "text", text: '<img src=x onerror="alert(1)"> <b>hi</b>' }] })
  })

  it("counts the characters a page has to type, without the markup", () => {
    expect(textLength("**ab** `c`\n\n- de")).toBe(2 + 1 + 1 + 2)
  })
})
