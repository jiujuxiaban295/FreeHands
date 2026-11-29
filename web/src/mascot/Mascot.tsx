import * as React from "react"

import { ANIMS, type AnimName, palette, SIZE } from "./sprites"

// Draws the pixel kangaroo on a canvas, one sprite pixel per canvas pixel; CSS scales it up with
// crisp edges. A loop plays until the animation changes; a one-shot stops on its last frame and
// reports that it ended.

function paint(ctx: CanvasRenderingContext2D, rows: string[], colours: Record<string, string>) {
  ctx.clearRect(0, 0, SIZE.w, SIZE.h)
  for (let y = 0; y < rows.length; y++) {
    const row = rows[y]
    let x = 0
    while (x < row.length) {
      const ch = row[x]
      let run = 1
      while (x + run < row.length && row[x + run] === ch) run++
      if (ch !== "." && colours[ch]) {
        ctx.fillStyle = colours[ch]
        ctx.fillRect(x, y, run, 1)
      }
      x += run
    }
  }
}

export function Mascot({ anim, dark, onEnd }: { anim: AnimName; dark: boolean; onEnd?: () => void }) {
  const canvas = React.useRef<HTMLCanvasElement>(null)
  const ended = React.useRef(onEnd)
  ended.current = onEnd

  React.useEffect(() => {
    const ctx = canvas.current?.getContext("2d")
    if (!ctx) return
    const colours = palette(dark)
    const { frames, loop } = ANIMS[anim]
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches
    let timer = 0
    let i = 0

    if (still) {
      // no motion: a loop rests on its first frame, a one-shot on where it would end
      paint(ctx, frames[loop ? 0 : frames.length - 1].rows, colours)
      if (!loop) timer = window.setTimeout(() => ended.current?.(), 0)
      return () => window.clearTimeout(timer)
    }

    const step = () => {
      paint(ctx, frames[i].rows, colours)
      const last = i === frames.length - 1
      if (last && !loop) {
        timer = window.setTimeout(() => ended.current?.(), frames[i].ms)
        return
      }
      timer = window.setTimeout(() => {
        i = (i + 1) % frames.length
        step()
      }, frames[i].ms)
    }
    step()
    return () => window.clearTimeout(timer)
  }, [anim, dark])

  return <canvas ref={canvas} width={SIZE.w} height={SIZE.h} role="img" aria-label="FreeHands 的像素袋鼠" />
}
