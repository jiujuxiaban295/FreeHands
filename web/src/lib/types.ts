// The shapes the Python server sends (freehands/web/server.py, timeline.py, projects.py).

export type ReqStatus = "draft" | "talking" | "awaiting_approval" | "approved" | "awaiting_acceptance" | "delivered" | "aborted"

export interface Project {
  id: string
  name: string
  path: string
  exists: boolean
  running?: boolean
}

export interface TaskInfo {
  id: string | null
  status: string
}

export interface ReqSummary {
  id: string
  text: string
  status: ReqStatus
  waiting: boolean
  task: TaskInfo | null
}

export interface ListResponse {
  requirements: ReqSummary[]
  running: boolean
  error: string | null
}

/** One entry of the conversation: the person's words, or FreeHands speaking. */
export interface TalkItem {
  id: string
  ts: number
  order: number
  kind: "requirement" | "plan" | "approval" | "replan" | "answer" | "report" | "notice" | "decision" | "working"
    | "accept" | "rework" | "say" | "start" | "ask"
  who: "human" | "freehands"
  text?: string
  summary?: string
  voided?: boolean
  /** say: the person said this instead of approving the plan that was shown */
  objects?: boolean
  add?: string[]
  drop?: string[]
  edit?: string[]
  decision?: string
  question?: string
  options?: string[]
  status?: string
  choice?: string | null
  detail?: string
  check?: string
  doing?: string
  started?: number
}

export interface ComposerState {
  mode: "new" | "talk" | "answer" | "approve" | "accept" | "done" | "working" | "idle"
  /** talk, working, idle: the person can still say "start" (stop asking, plan with what you have) */
  can_start?: boolean
  decision?: string
  question?: string
  options?: string[]
  can_add_check?: boolean
  status?: ReqStatus
  /** accept: how many delivery reports there are so far */
  reports?: number
}

/** One entry of the work log. The server sends many kinds; fields are read by kind. */
export interface LogItem {
  id: string
  ts: number
  who: "human" | "planner" | "implementer" | "reviewer" | "researcher" | "system"
  kind: string
  agent?: string
  task?: string
  [field: string]: unknown
}

export interface Detail {
  requirement: { id: string; text: string; status: ReqStatus }
  items: TalkItem[]
  log: LogItem[] | null
  composer: ComposerState
  running: boolean
}

export interface FolderInfo {
  path: string
  parent: string | null
  dirs: { name: string; path: string; git: boolean; project: boolean }[]
  git: boolean
  empty: boolean
  project: boolean
}
