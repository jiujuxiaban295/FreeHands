// The Python side: `python -m freehands --home H gateway`, one JSON object per line each way (freehands/gateway.py).
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process"
import { createInterface } from "node:readline"

import type { State } from "./types.ts"

type Pending = { resolve: (value: unknown) => void; reject: (error: Error) => void }

export class GatewayClient {
  private child: ChildProcessWithoutNullStreams
  private next = 1
  private pending = new Map<number, Pending>()
  private stateListeners: ((state: State) => void)[] = []
  private exitListeners: ((code: number | null) => void)[] = []
  readonly stderr: string[] = [] // the last lines the Python side wrote to standard error, for the work log
  exited = false

  constructor(python: string, home: string, env: NodeJS.ProcessEnv = process.env) {
    this.child = spawn(python, ["-m", "freehands", "--home", home, "gateway"], {
      env, stdio: ["pipe", "pipe", "pipe"],
    })
    createInterface({ input: this.child.stdout }).on("line", (line) => this.receive(line))
    // Always drained: a harness the scheduler starts writes here, and a full pipe would stall it.
    createInterface({ input: this.child.stderr }).on("line", (line) => {
      this.stderr.push(line)
      if (this.stderr.length > 200) this.stderr.shift()
    })
    this.child.on("exit", (code) => {
      this.exited = true
      for (const p of this.pending.values()) p.reject(new Error("FreeHands 的后台进程已经退出"))
      this.pending.clear()
      for (const listener of this.exitListeners) listener(code)
    })
    this.child.on("error", (error) => {
      this.stderr.push(String(error))
      this.exited = true
      for (const listener of this.exitListeners) listener(null)
    })
  }

  onState(listener: (state: State) => void): void {
    this.stateListeners.push(listener)
  }

  onExit(listener: (code: number | null) => void): void {
    this.exitListeners.push(listener)
  }

  call<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    if (this.exited) return Promise.reject(new Error("FreeHands 的后台进程已经退出"))
    const id = this.next++
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { resolve: resolve as (value: unknown) => void, reject })
      this.child.stdin.write(JSON.stringify({ id, method, params }) + "\n")
    })
  }

  /** Close its input: the gateway stops the scheduler (its sessions wind down first) and exits. */
  close(): Promise<void> {
    if (this.exited) return Promise.resolve()
    return new Promise((resolve) => {
      this.onExit(() => resolve())
      this.child.stdin.end()
    })
  }

  private receive(line: string): void {
    let msg: { type?: string; id?: number; result?: unknown; error?: string; state?: State }
    try {
      msg = JSON.parse(line)
    } catch {
      this.stderr.push(`(not JSON from the gateway) ${line}`)
      return
    }
    if (msg.type === "state" && msg.state) {
      for (const listener of this.stateListeners) listener(msg.state)
    } else if (msg.type === "result" && typeof msg.id === "number") {
      const p = this.pending.get(msg.id)
      if (!p) return
      this.pending.delete(msg.id)
      if (msg.error) p.reject(new Error(msg.error))
      else p.resolve(msg.result)
    }
  }
}
