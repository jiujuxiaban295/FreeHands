// The pieces of the screen. UserMessage follows pi's user-message component (earendil-works/pi,
// packages/coding-agent/src/modes/interactive/components/user-message.ts, MIT): the person's words in a block
// of their own background, as markdown.
import {
  Box, CURSOR_MARKER, Editor, Markdown, SelectList, Text, truncateToWidth, visibleWidth,
  type Component, type EditorOptions, type Focusable, type SelectItem, type TUI,
} from "@earendil-works/pi-tui"

import { bold, type Paint, type Theme } from "./theme.ts"

export class UserMessage extends Box {
  constructor(text: string, theme: Theme) {
    super(1, 1, theme.userBg)
    this.addChild(new Markdown(text, 0, 0, theme.markdown))
  }
}

/** pi-tui's editor with a hint while it is empty, in the dim colour, after the cursor. */
export class PromptEditor extends Editor {
  placeholder = ""
  private hint: Paint

  constructor(tui: TUI, theme: Theme, options?: EditorOptions) {
    super(tui, { borderColor: theme.fg.border, selectList: theme.select }, options)
    this.hint = theme.fg.dim
  }

  override render(width: number): string[] {
    const lines = super.render(width)
    if (!this.placeholder || this.getText() !== "" || lines.length < 3) return lines
    const out = [...lines]
    let at = out.findIndex((l) => l.includes(CURSOR_MARKER))
    if (at < 0) at = 1
    const head = out[at].replace(/ +$/, "")
    const room = width - visibleWidth(head) - 1
    if (room > 0) out[at] = head + this.hint(truncateToWidth(this.placeholder, room))
    return out
  }
}

/** Choices inside the input box: a question line and a list, between the editor's two rules. */
export class ChoiceBox implements Component, Focusable {
  readonly list: SelectList
  focused = false
  capturesViewportInput = true

  constructor(private question: string, items: SelectItem[], private theme: Theme,
              onSelect: (item: SelectItem) => void) {
    this.list = new SelectList(items, 8, theme.select)
    this.list.onSelect = onSelect
  }

  handleInput(data: string): void {
    this.list.handleInput(data)
  }

  render(width: number): string[] {
    const rule = this.theme.fg.border("─".repeat(Math.max(0, width)))
    return [rule, truncateToWidth(" " + this.theme.fg.muted(this.question), width), ...this.list.render(width), rule]
  }

  invalidate(): void {
    this.list.invalidate()
  }
}

const SPINNER = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

/** One line in place of the input box while FreeHands works, or when there is nothing to answer. */
export class StatusLine implements Component {
  text = ""
  detail = ""
  paint: Paint
  spinning = false
  private frame = 0

  constructor(private theme: Theme) {
    this.paint = theme.fg.text
  }

  tick(): void {
    this.frame = (this.frame + 1) % SPINNER.length
  }

  render(width: number): string[] {
    const mark = this.spinning ? this.theme.fg.accent(SPINNER[this.frame]) + " " : ""
    const line = " " + mark + this.paint(this.text) + (this.detail ? this.theme.fg.dim(" · " + this.detail) : "")
    return ["", truncateToWidth(line, width), ""]
  }

  invalidate(): void {}
}

/** The key hints on the left, the requirement's state on the right. */
export class Footer implements Component {
  left = ""
  right = ""
  rightPaint: Paint

  constructor(private theme: Theme) {
    this.rightPaint = theme.fg.muted
  }

  render(width: number): string[] {
    const right = this.right ? this.rightPaint(this.right) + " " : ""
    const room = Math.max(0, width - visibleWidth(right) - 2)
    const left = truncateToWidth(this.theme.fg.dim(this.left), room)
    const gap = Math.max(1, width - 1 - visibleWidth(left) - visibleWidth(right))
    return [truncateToWidth(" " + left + " ".repeat(gap) + right, width)]
  }

  invalidate(): void {}
}

/** The first line: where you are. */
export class Header implements Component {
  project = ""
  path = ""
  title = ""
  mode = ""

  constructor(private theme: Theme) {}

  render(width: number): string[] {
    const where = this.theme.fg.dim(` · ${this.project} · ${this.path}`)
    const line = " " + bold(this.theme.fg.accent("FreeHands")) + where
    const second = this.mode ? this.theme.fg.warning(this.mode) : this.title ? bold(this.theme.fg.text(this.title)) : ""
    return ["", truncateToWidth(line, width), second ? truncateToWidth(" " + second, width) : "", ""]
  }

  invalidate(): void {}
}

export function plainLine(text: string, paint: Paint): Text {
  return new Text(paint(text), 1, 0)
}
