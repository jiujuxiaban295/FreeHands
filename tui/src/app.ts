// The terminal page: the conversation above, the input box (or one status line while FreeHands works) below.
import {
  Container, Markdown, matchesKey, ScrollView, SelectList, Spacer, Text, truncateToWidth, visibleWidth, VStack,
  type Component, type Focusable, type OverlayHandle, type SelectItem, type TUI,
} from "@earendil-works/pi-tui"

import { ChoiceBox, Footer, Header, plainLine, PromptEditor, StatusLine, UserMessage } from "./components.ts"
import type { GatewayClient } from "./gateway.ts"
import type { Paint, Theme } from "./theme.ts"
import type { State } from "./types.ts"
import { blocksOf, elapsed, headline, inputOf, isCustom, logLines, requirementStatus, statusOf, type Input, type Status } from "./view.ts"

const KEYS = {
  editor: "enter 发送 · ctrl+r 切换需求 · ctrl+o 工作记录 · ctrl+c 退出",
  start: "enter 发送 · ctrl+s 别再问了，直接写计划 · ctrl+o 工作记录",
  back: "enter 发送 · esc 回到选项 · ctrl+o 工作记录",
  choice: "↑↓ 选择 · enter 确定 · ctrl+r 切换需求 · ctrl+o 工作记录",
  status: "ctrl+n 新需求 · ctrl+r 切换需求 · ctrl+o 工作记录 · ctrl+c 退出（下次打开接着做）",
  log: "ctrl+o 回到对话 · ctrl+c 退出",
}

export class App {
  state: State | null = null
  custom = false
  showLog = false
  readonly root: Component
  private header: Header
  private transcript = new Container()
  private scroll: ScrollView
  private bottom = new Container()
  private footer: Footer
  private editor: PromptEditor
  private status: StatusLine
  private choice: ChoiceBox | null = null
  private input: Input | null = null
  private inputKey = ""
  private transcriptKey = ""
  private flashText = ""
  private flashUntil = 0
  private quitArmedUntil = 0
  private switcher: OverlayHandle | null = null
  private timer: NodeJS.Timeout

  constructor(private tui: TUI, private gateway: GatewayClient, private theme: Theme,
              private quit: () => void) {
    this.header = new Header(theme)
    this.footer = new Footer(theme)
    this.status = new StatusLine(theme)
    this.editor = new PromptEditor(tui, theme, { paddingX: 1 })
    this.editor.onSubmit = (text) => void this.submit(text)
    this.scroll = new ScrollView(this.transcript, { follow: "end", primary: true, overscroll: "chain" })
    this.root = new VStack([
      { component: this.header, basis: "auto" },
      { component: this.scroll, basis: 0, grow: 1, minSize: 1 },
      { component: this.bottom, basis: "auto", shrink: 1, minSize: 1 },
    ])
    tui.addInputListener((data) => this.key(data))
    gateway.onState((state) => this.setState(state))
    this.timer = setInterval(() => this.tick(), 100)
  }

  stop(): void {
    clearInterval(this.timer)
  }

  // --- the state ---------------------------------------------------------------------------------

  setState(state: State): void {
    const before = this.state
    this.state = state
    if (before && (before.selected !== state.selected || before.composer.mode !== state.composer.mode)) this.custom = false
    this.render()
  }

  private render(): void {
    const state = this.state
    if (!state) return
    const req = state.detail?.requirement
    this.header.project = state.project.name
    this.header.path = state.project.path.replace(process.env.HOME || "\0", "~")
    this.header.title = req ? headline(req.text, 60) : ""
    this.header.mode = this.showLog ? "工作记录" : ""
    this.renderTranscript(state)
    this.renderInput(state)
    this.renderFooter(state)
    this.tui.requestRender()
  }

  private renderTranscript(state: State): void {
    const log = this.showLog ? state.detail?.log ?? [] : null
    const blocks = log ? null : state.detail ? blocksOf(state.detail.items) : null
    const key = JSON.stringify([this.showLog, log, blocks, blocks ? null : state.requirements, log ? this.gateway.stderr.slice(-20) : null])
    if (key === this.transcriptKey) return
    this.transcriptKey = key
    const t = this.transcript
    t.clear()
    const fg = this.theme.fg
    if (log) {
      if (!log.length) t.addChild(plainLine("还没有记录。", fg.dim))
      for (const line of logLines(log)) {
        const paint: Paint = line.tone ? fg[line.tone === "muted" ? "dim" : line.tone] : fg.text
        t.addChild(new Text(fg.dim(`${line.time} `) + fg.muted(line.who.padEnd(4, "　")) + " " + paint(line.text), 1, 0))
      }
      const errors = this.gateway.stderr.slice(-20)
      if (errors.length) {
        t.addChild(new Spacer(1))
        t.addChild(plainLine("后台输出（最后几行）", fg.muted))
        for (const line of errors) t.addChild(plainLine(line, fg.dim))
      }
      return
    }
    if (!blocks) { // a new requirement: what was asked before, and what happens next
      if (state.requirements.length) {
        t.addChild(plainLine("最近的需求（ctrl+r 切换）", fg.muted))
        for (const r of state.requirements.slice(0, 6)) {
          t.addChild(new Text("  " + fg.text(headline(r.text, 50)) + "   " + fg.dim(requirementStatus(r)), 1, 0))
        }
        t.addChild(new Spacer(1))
      }
      t.addChild(plainLine("写下你要的结果。FreeHands 先给你一份计划，你点头以后它自己做完、自己检查，最后交给你验收。", fg.muted))
      return
    }
    for (const b of blocks) {
      if (b.kind === "you") t.addChild(new UserMessage(b.text, this.theme))
      else if (b.kind === "say") {
        t.addChild(plainLine("FreeHands", fg.dim))
        t.addChild(new Markdown(b.markdown, 1, 0, this.theme.markdown))
      } else t.addChild(plainLine(b.text, fg[b.tone === "muted" ? "dim" : b.tone]))
      t.addChild(new Spacer(1))
    }
  }

  private renderInput(state: State): void {
    const input = this.showLog ? null : inputOf(state, this.custom)
    const key = JSON.stringify(input)
    if (key === this.inputKey) return
    const was = this.input
    this.inputKey = key
    this.input = input
    this.bottom.clear()
    this.choice = null
    let focus: (Component & Focusable) | null = null
    if (input?.kind === "editor") {
      this.editor.placeholder = input.placeholder
      if (was?.kind !== "editor" || was.action !== input.action) this.editor.setText("")
      if (input.status) { // before the plan: what FreeHands is doing, and the box to speak in below it
        this.showStatus(input.status)
        this.bottom.addChild(this.status)
      }
      this.bottom.addChild(this.editor)
      focus = this.editor
    } else if (input?.kind === "choice") {
      this.choice = new ChoiceBox(input.question, input.items, this.theme, (item) => void this.choose(item))
      this.bottom.addChild(this.choice)
      focus = this.choice
    } else if (input?.kind === "status") {
      this.showStatus(input)
      this.bottom.addChild(this.status)
    }
    this.bottom.addChild(this.footer)
    if (!this.switcher) this.tui.setFocus(focus)
  }

  private showStatus(status: Status): void {
    this.status.text = status.text
    this.status.paint = status.tone === "error" ? this.theme.fg.error : this.theme.fg.text
    this.status.spinning = status.spinner
    this.status.detail = status.spinner ? elapsed(status.since, Date.now() / 1000) : ""
  }

  private renderFooter(state: State): void {
    const input = this.input
    const now = Date.now()
    if (now < this.flashUntil) {
      this.footer.left = this.flashText
    } else if (this.showLog || !input) {
      this.footer.left = KEYS.log
    } else if (input.kind === "editor") {
      this.footer.left = input.back ? KEYS.back : input.start ? KEYS.start : KEYS.editor
    } else {
      this.footer.left = input.kind === "choice" ? KEYS.choice : KEYS.status
    }
    const s = statusOf(state)
    this.footer.right = s.text
    this.footer.rightPaint = s.tone === "warning" ? this.theme.fg.warning : s.tone === "success" ? this.theme.fg.success : this.theme.fg.muted
  }

  private tick(): void {
    const input = this.input
    const status = input?.kind === "status" ? input : input?.kind === "editor" ? input.status : undefined
    if (this.flashUntil && Date.now() >= this.flashUntil) {
      this.flashUntil = 0
      if (this.state) this.renderFooter(this.state)
      this.tui.requestRender()
    }
    if (status?.spinner) {
      this.status.tick()
      const since = elapsed(status.since, Date.now() / 1000)
      this.status.detail = [since, "需要你的时候会停下来问你"].filter(Boolean).join(" · ")
      this.tui.requestRender()
    }
  }

  flash(text: string, ms = 4000): void {
    this.flashText = text
    this.flashUntil = Date.now() + ms
    if (this.state) this.renderFooter(this.state)
    this.tui.requestRender()
  }

  // --- what the person does ----------------------------------------------------------------------

  private async submit(raw: string): Promise<void> {
    const input = this.input
    const text = raw.trim()
    if (!text || input?.kind !== "editor") return
    this.editor.addToHistory?.(raw)
    this.editor.setText("")
    try {
      if (input.action === "submit") await this.gateway.call("submit", { text: raw })
      else if (input.action === "say") await this.gateway.call("say", { text: raw })
      else if (input.action === "answer") await this.gateway.call("answer", { decision: input.decision, choice: null, note: raw })
      else await this.gateway.call("reply", { text: raw })
      this.custom = false
    } catch (error) {
      this.editor.setText(raw) // nothing is lost when the store refuses it
      this.flash(`没有发出去：${(error as Error).message}`, 8000)
    }
  }

  private async choose(item: SelectItem): Promise<void> {
    const input = this.input
    if (input?.kind !== "choice") return
    if (isCustom(item.value)) {
      this.custom = true
      this.render()
      return
    }
    try {
      if (item.value === "approve") await this.gateway.call("approve")
      else await this.gateway.call("answer", { decision: input.decision, choice: Number(item.value), note: "" })
    } catch (error) {
      this.flash(`没有发出去：${(error as Error).message}`, 8000)
    }
  }

  private select(rid: string | null): void {
    this.showLog = false
    void this.gateway.call("log", { on: false })
    void this.gateway.call("select", { rid })
  }

  private key(data: string): { consume?: boolean } | undefined {
    if (matchesKey(data, "ctrl+c")) {
      if (Date.now() < this.quitArmedUntil) {
        this.quit()
      } else {
        this.quitArmedUntil = Date.now() + 3000
        this.flash("再按一次 ctrl+c 退出。正在做的工作会停下，下次打开 freehands 接着做。", 3000)
      }
      return { consume: true }
    }
    if (this.switcher) return undefined // the switcher's list has the keys
    if (matchesKey(data, "ctrl+o")) {
      this.showLog = !this.showLog
      void this.gateway.call("log", { on: this.showLog })
      this.render()
      return { consume: true }
    }
    if (matchesKey(data, "ctrl+n")) {
      this.select(null)
      return { consume: true }
    }
    if (matchesKey(data, "ctrl+r")) {
      this.openSwitcher()
      return { consume: true }
    }
    if (matchesKey(data, "ctrl+s") && this.input?.kind === "editor" && this.input.start) {
      void this.gateway.call("start").catch((error: Error) => this.flash(`没有发出去：${error.message}`, 8000))
      return { consume: true }
    }
    if (matchesKey(data, "escape") && this.custom) {
      this.custom = false
      this.render()
      return { consume: true }
    }
    return undefined
  }

  private openSwitcher(): void {
    const state = this.state
    if (!state) return
    const items: SelectItem[] = [
      { value: "", label: "＋ 新需求" },
      ...state.requirements.map((r) => ({ value: r.id, label: headline(r.text, 50), description: requirementStatus(r) })),
    ]
    const panel = new SwitcherPanel(items, this.theme)
    const selected = items.findIndex((i) => i.value === (state.selected ?? ""))
    if (selected > 0) panel.list.setSelectedIndex(selected)
    const close = () => {
      this.switcher?.hide()
      this.switcher = null
      this.inputKey = "" // put the focus back where it was
      this.render()
    }
    panel.list.onSelect = (item) => {
      close()
      this.select(item.value || null)
    }
    panel.list.onCancel = close
    this.switcher = this.tui.showOverlay(panel, { width: "70%", minWidth: 40, maxHeight: "70%", anchor: "center" })
  }
}

/** ctrl+r: the requirements of this project, newest first. */
class SwitcherPanel implements Component, Focusable {
  readonly list: SelectList
  focused = false
  capturesViewportInput = true

  constructor(items: SelectItem[], private theme: Theme) {
    this.list = new SelectList(items, 12, theme.select, { minPrimaryColumnWidth: 30 })
  }

  handleInput(data: string): void {
    this.list.handleInput(data)
  }

  render(width: number): string[] {
    const fg = this.theme.fg
    const rule = fg.borderMuted("─".repeat(width))
    const body = this.list.render(Math.max(1, width - 2)).map((l) => " " + l)
    return [rule, truncateToWidth(" " + fg.muted("切换需求 · enter 打开 · esc 关闭"), width), "", ...body, rule]
      .map((l) => this.theme.userBg(padTo(l, width)))
  }

  invalidate(): void {
    this.list.invalidate()
  }
}

function padTo(line: string, width: number): string {
  const cut = truncateToWidth(line, width, "")
  return cut + " ".repeat(Math.max(0, width - visibleWidth(cut)))
}
