// Colours: pi's own dark and light themes (earendil-works/pi, packages/coding-agent/src/modes/interactive/theme,
// MIT), the subset this page uses. pi picks one by the terminal's background; we read $FREEHANDS_THEME, then
// $COLORFGBG, and fall back to dark.
import { colorToRgb, foregroundAnsi, backgroundAnsi, parseColor, rgbColor, type MarkdownTheme, type SelectListTheme } from "@earendil-works/pi-tui"

const DARK = {
  accent: "okhsl(295 50% 67%)", border: "okhsl(231 57% 65%)", borderMuted: "okhsl(229 8% 53%)",
  success: "okhsl(159 59% 67%)", error: "okhsl(20 72% 67%)", warning: "okhsl(83 88% 67%)",
  muted: "okhsl(229 6% 67%)", dim: "okhsl(229 8% 56%)", text: "okhsl(234 3% 89%)",
  userBg: "okhsl(233 41% 24%)", link: "okhsl(232 54% 67%)", codeBlock: "okhsl(159 59% 67%)",
}
const LIGHT: typeof DARK = {
  accent: "okhsl(295 60% 46%)", border: "okhsl(231 67% 55%)", borderMuted: "okhsl(235 7% 66%)",
  success: "okhsl(159 75% 46%)", error: "okhsl(20 91% 47%)", warning: "okhsl(83 99% 47%)",
  muted: "okhsl(229 8% 47%)", dim: "okhsl(229 7% 59%)", text: "okhsl(225 5% 27%)",
  userBg: "okhsl(235 19% 91%)", link: "okhsl(231 68% 47%)", codeBlock: "okhsl(159 75% 46%)",
}

export type ColorName = keyof typeof DARK
export type Paint = (text: string) => string

export function isLight(env: NodeJS.ProcessEnv = process.env): boolean {
  const asked = (env.FREEHANDS_THEME || "").toLowerCase()
  if (asked === "light" || asked === "dark") return asked === "light"
  const bg = Number((env.COLORFGBG || "").split(";").pop())
  return Number.isInteger(bg) && (bg === 7 || bg >= 9) // the light ANSI backgrounds
}

export class Theme {
  readonly fg: Record<ColorName, Paint>
  readonly userBg: Paint
  readonly markdown: MarkdownTheme
  readonly select: SelectListTheme

  constructor(light = isLight()) {
    const palette = light ? LIGHT : DARK
    const mode = "truecolor"
    const solid = (value: string) => {
      const { r, g, b } = colorToRgb(parseColor(value)) // converted once: okhsl is not cheap
      return rgbColor(r, g, b)
    }
    const fg = {} as Record<ColorName, Paint>
    for (const name of Object.keys(palette) as ColorName[]) {
      const code = foregroundAnsi(solid(palette[name]), mode)
      fg[name] = (text) => code + text + "\x1b[39m"
    }
    this.fg = fg
    const bgCode = backgroundAnsi(solid(palette.userBg), mode)
    this.userBg = (text) => bgCode + text + "\x1b[49m"
    this.markdown = {
      heading: (t) => bold(fg.warning(t)), link: fg.link, linkUrl: fg.muted, code: fg.accent,
      codeBlock: fg.codeBlock, codeBlockBorder: fg.muted, quote: fg.muted, quoteBorder: fg.muted, hr: fg.muted,
      listBullet: fg.accent, bold, italic: (t) => "\x1b[3m" + t + "\x1b[23m",
      strikethrough: (t) => "\x1b[9m" + t + "\x1b[29m", underline: (t) => "\x1b[4m" + t + "\x1b[24m",
    }
    this.select = {
      selectedPrefix: fg.accent, selectedText: (t) => bold(fg.accent(t)), description: fg.muted,
      scrollInfo: fg.dim, noMatch: fg.dim,
    }
  }
}

export const bold: Paint = (t) => "\x1b[1m" + t + "\x1b[22m"
