// `freehands` (freehands/cli.py `cmd_tui`) runs this with FREEHANDS_HOME and FREEHANDS_PYTHON set.
import { ProcessTerminal, TuiAltScreen } from "@earendil-works/pi-tui"

import { App } from "./app.ts"
import { GatewayClient } from "./gateway.ts"
import { Theme } from "./theme.ts"

const home = process.env.FREEHANDS_HOME
if (!home || !process.stdin.isTTY || !process.stdout.isTTY) {
  process.stderr.write(home ? "the terminal page needs a terminal\n" : "start it with `freehands`\n")
  process.exit(2)
}

const gateway = new GatewayClient(process.env.FREEHANDS_PYTHON || "python3", home)
const tui = new TuiAltScreen(new ProcessTerminal(), false, undefined, { mouse: true })
let quitting = false

async function quit(code = 0): Promise<void> {
  if (quitting) return
  quitting = true
  app.stop()
  tui.stop()
  process.stdout.write("FreeHands 正在停下正在做的工作，下次打开 freehands 会接着做……\n")
  await gateway.close()
  process.exit(code)
}

const app = new App(tui, gateway, new Theme(), () => void quit())
tui.setLayoutRoot(app.root)
gateway.onExit((code) => {
  if (quitting) return
  quitting = true
  app.stop()
  tui.stop()
  process.stderr.write(`FreeHands 的后台进程意外退出了（${code}）。最后的输出：\n${gateway.stderr.slice(-30).join("\n")}\n`)
  process.exit(1)
})
process.on("SIGTERM", () => void quit())
process.on("SIGHUP", () => void quit())
tui.start()
