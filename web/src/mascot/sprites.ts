import ask from "./frames/anim-ask.json"
import done from "./frames/anim-done.json"
import flip from "./frames/anim-flip.json"
import idle from "./frames/anim-idle.json"
import rest from "./frames/anim-rest.json"
import typing from "./frames/anim-typing.json"
import base from "./frames/roo-base.json"

// The kangaroo is drawn as character grids: one character per pixel, "." for nothing. An animation
// frame lists only the rows it changes on top of the base sprite (or of an earlier frame), so the
// parts that do not move stay pixel-identical. web/tools/pixel/ has the tools that preview them.

export type AnimName = "typing" | "idle" | "ask" | "done" | "rest" | "flip"

interface RawFrame {
  ms: number
  rows?: string[]
  set?: Record<string, string>
  like?: number
}
interface RawAnim {
  loop?: boolean
  frames: RawFrame[]
  extraPalette?: Record<string, string>
  extraPaletteDark?: Record<string, string>
}

export interface Anim {
  loop: boolean
  frames: { ms: number; rows: string[] }[]
}

export const SIZE = { w: base.w as number, h: base.h as number, ledge: base.ledge as number }

const RAW: Record<AnimName, RawAnim> = { typing, idle, ask, done, rest, flip } as unknown as Record<AnimName, RawAnim>

function expand(raw: RawAnim): Anim {
  const frames: { ms: number; rows: string[] }[] = []
  for (const f of raw.frames) {
    let rows: string[]
    if (f.rows) rows = f.rows
    else {
      rows = [...(f.like !== undefined ? frames[f.like].rows : (base.rows as string[]))]
      for (const [y, row] of Object.entries(f.set || {})) rows[Number(y)] = row
    }
    frames.push({ ms: f.ms, rows })
  }
  return { loop: raw.loop !== false, frames }
}

export const ANIMS = Object.fromEntries(
  (Object.keys(RAW) as AnimName[]).map((name) => [name, expand(RAW[name])])
) as Record<AnimName, Anim>

/** character -> colour, for the light or the dark theme */
export function palette(dark: boolean): Record<string, string> {
  const colours: Record<string, string> = { ...(base.palette as Record<string, string>) }
  for (const raw of Object.values(RAW)) Object.assign(colours, raw.extraPalette || {})
  if (dark) {
    Object.assign(colours, (base as { paletteDark?: Record<string, string> }).paletteDark || {})
    for (const raw of Object.values(RAW)) Object.assign(colours, raw.extraPaletteDark || {})
  }
  return colours
}
