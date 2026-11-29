import { describe, expect, it } from "vitest"

import { ANIMS, palette, SIZE } from "./sprites"

describe("the kangaroo's frames", () => {
  it("are all the sprite's size and use only colours of the palette", () => {
    const colours = new Set([...Object.keys(palette(false)), "."])
    for (const [name, anim] of Object.entries(ANIMS)) {
      expect(anim.frames.length, name).toBeGreaterThan(0)
      anim.frames.forEach((frame, i) => {
        expect(frame.rows.length, `${name} frame ${i}`).toBe(SIZE.h)
        frame.rows.forEach((row, y) => {
          expect(row.length, `${name} frame ${i} row ${y}`).toBe(SIZE.w)
          for (const ch of row) expect(colours.has(ch), `${name} frame ${i} row ${y}: "${ch}"`).toBe(true)
        })
      })
    }
  })

  it("only ever hang the leg and the tail below the edge they sit on", () => {
    // row SIZE.ledge is the pad's top edge: the body stays above it in every frame
    for (const [name, anim] of Object.entries(ANIMS)) {
      anim.frames.forEach((frame, i) => {
        const below = frame.rows.slice(SIZE.ledge).join("")
        expect(below.includes("h") || below.includes("d"), `${name} frame ${i}: hoodie below the edge`).toBe(false)
      })
    }
  })

  it("close the laptop once and then rest; the others loop, the page-turn reaction does not", () => {
    expect(ANIMS.done.loop).toBe(false)
    expect(ANIMS.flip.loop).toBe(false)
    for (const name of ["typing", "idle", "ask", "rest"] as const) expect(ANIMS[name].loop, name).toBe(true)
  })

  it("has a dark palette that differs only where a colour would vanish", () => {
    expect(palette(true)["#"]).not.toBe(palette(false)["#"])
    expect(palette(true).c).toBe(palette(false).c)
  })
})
