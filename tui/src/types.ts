// What the gateway sends (freehands/gateway.py `Gateway.state`, freehands/timeline.py).

export interface Item {
  id: string
  kind: string
  who: string
  ts: number
  text?: string
  summary?: string
  voided?: boolean
  add?: string[]
  drop?: string[]
  edit?: string[]
  choice?: string | null
  check?: string
  question?: string
  options?: string[]
  status?: string
  detail?: string
  doing?: string
  started?: number
  objects?: boolean
}

export interface LogItem {
  id: string
  kind: string
  who: string
  ts: number
  agent?: string
  [key: string]: unknown
}

export interface Requirement {
  id: string
  text: string
  status: string
  waiting: boolean
}

export type Composer =
  | { mode: "new" }
  | { mode: "talk"; can_start: boolean }
  | { mode: "approve"; task: string | null }
  | { mode: "answer"; decision: string; question: string; options: string[]; can_add_check: boolean; free: boolean }
  | { mode: "accept"; reports: number }
  | { mode: "done"; status: string }
  | { mode: "working"; can_start?: boolean }
  | { mode: "idle"; can_start?: boolean }

export interface State {
  project: { name: string; path: string }
  requirements: Requirement[]
  selected: string | null
  detail: { requirement: { id: string; text: string; status: string }; items: Item[]; log: LogItem[] | null } | null
  composer: Composer
  running: boolean
  error: string
}
