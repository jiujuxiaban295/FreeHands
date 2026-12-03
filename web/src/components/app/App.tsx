import { Menu, PanelRight } from "lucide-react"
import * as React from "react"

import { Button } from "@/components/ui/button"
import { api } from "@/lib/api"
import { headline, requirementChip } from "@/lib/format"
import { deskOf } from "@/lib/pages"
import type { ComposerState, Detail, ListResponse, Project } from "@/lib/types"
import { cn } from "@/lib/utils"

import { BookletReader } from "./BookletReader"
import { Composer, type ComposerActions } from "./Composer"
import { Desk, type DeskPage } from "./Desk"
import { FolderPicker } from "./FolderPicker"
import { Sidebar } from "./Sidebar"
import { StatusChip } from "./StatusChip"
import { WorkLog } from "./WorkLog"

// The whole page. Two voices only: the person, and FreeHands. Where the page is — which project,
// which requirement — lives in the address after "#", as it always has: #<project>/<requirement>.

interface Route {
  pid: string | null
  rid: string | null
}

function readRoute(): Route {
  const [pid, rid] = window.location.hash.replace(/^#/, "").split("/")
  return { pid: pid || null, rid: rid || null }
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

export default function App() {
  const [dark, setDark] = React.useState(() => document.documentElement.dataset.theme !== "light")
  const [projects, setProjects] = React.useState<Project[] | null>(null)
  const [route, setRoute] = React.useState<Route>(readRoute)
  const [list, setList] = React.useState<ListResponse | null>(null)
  const [detail, setDetail] = React.useState<Detail | null>(null)
  const [trouble, setTrouble] = React.useState<string | null>(null)
  const [showLog, setShowLog] = React.useState(false)
  const [reading, setReading] = React.useState(false)
  const [picking, setPicking] = React.useState(false)
  const [menu, setMenu] = React.useState(false)
  const [draft, setDraft] = React.useState("")

  // the poll reads these, so it always asks about what is on screen now
  const at = React.useRef(route)
  at.current = route
  const wantLog = React.useRef(showLog)
  wantLog.current = showLog

  const go = React.useCallback((pid: string | null, rid: string | null) => {
    const hash = pid ? "#" + pid + (rid ? "/" + rid : "") : ""
    window.history.replaceState(null, "", window.location.pathname + hash)
    const before = at.current
    at.current = { pid, rid }
    setRoute({ pid, rid })
    if (before.pid !== pid) setList(null)
    if (before.pid !== pid || before.rid !== rid) {
      setDetail(null)
      setReading(false)
    }
    if (!rid) setShowLog(false)
    setMenu(false)
  }, [])

  const refresh = React.useCallback(async () => {
    const { pid, rid } = at.current
    if (!pid) return
    try {
      const l = await api.list(pid)
      // an answer about a page the person has since left is dropped, not shown
      if (at.current.pid !== pid) return
      setList((prev) => (same(prev, l) ? prev : l))
      if (rid) {
        const d = await api.detail(pid, rid, wantLog.current)
        if (at.current.pid === pid && at.current.rid === rid) setDetail((prev) => (same(prev, d) ? prev : d))
      }
      setTrouble(null)
    } catch (e) {
      if (at.current.pid === pid && at.current.rid === rid) setTrouble("连不上 FreeHands：" + message(e))
    }
  }, [])

  // start: the known projects, then whatever the address names
  React.useEffect(() => {
    let alive = true
    api
      .projects()
      .then(async (found) => {
        if (!alive) return
        setProjects(found)
        const { pid, rid } = readRoute()
        if (!pid || !found.some((p) => p.id === pid && p.exists)) return go(null, null)
        if (!rid) {
          // no requirement named: the newest one, if there is any
          const l = await api.list(pid).catch(() => null)
          if (alive && l) {
            setList(l)
            if (l.requirements[0]) go(pid, l.requirements[0].id)
          }
        }
      })
      .catch((e) => alive && setTrouble("连不上 FreeHands：" + message(e)))
    return () => {
      alive = false
    }
  }, [go])

  React.useEffect(() => {
    void refresh()
    const timer = window.setInterval(() => void refresh(), 1500)
    return () => window.clearInterval(timer)
  }, [refresh, route.pid, route.rid, showLog])

  React.useEffect(() => {
    const changed = () => {
      const next = readRoute()
      if (next.pid !== at.current.pid || next.rid !== at.current.rid) go(next.pid, next.rid)
    }
    window.addEventListener("hashchange", changed)
    return () => window.removeEventListener("hashchange", changed)
  }, [go])

  React.useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape" && showLog && !picking && !reading) setShowLog(false)
    }
    window.addEventListener("keydown", key)
    return () => window.removeEventListener("keydown", key)
  }, [showLog, picking, reading])

  const toggleTheme = () => {
    const next = dark ? "light" : "dark"
    document.documentElement.dataset.theme = next
    try {
      localStorage.setItem("freehands-theme", next)
    } catch {
      // private mode: the choice just does not outlive the tab
    }
    setDark(!dark)
  }

  const project = (projects || []).find((p) => p.id === route.pid && p.exists) || null
  const pid = project?.id || null
  const rid = pid ? route.rid : null
  const shown = detail && detail.requirement.id === rid ? detail : null
  const summary = (list?.requirements || []).find((r) => r.id === rid) || null

  const actions: ComposerActions = {
    submit: async (text, research) => {
      if (!pid) return
      const created = await api.submit(pid, text, research)
      go(pid, created)
      await refresh()
    },
    say: async (text) => {
      if (pid && rid) await api.say(pid, rid, text)
      await refresh()
    },
    start: async () => {
      if (pid && rid) await api.start(pid, rid)
      await refresh()
    },
    approve: async () => {
      if (pid && rid) await api.approve(pid, rid)
      await refresh()
    },
    answer: async (decision, choice, note, check) => {
      if (pid) await api.answer(pid, decision, choice, note, check)
      await refresh()
    },
    accept: async (note) => {
      if (pid && rid) await api.accept(pid, rid, note)
      await refresh()
    },
    rework: async (note) => {
      if (pid && rid) await api.rework(pid, rid, note)
      await refresh()
    },
    run: async () => {
      if (pid) await api.run(pid)
      await refresh()
    },
    startNew: () => go(pid, null),
  }

  // what lies on the pad
  let page: DeskPage
  let kept = shown ? deskOf(shown).kept : []
  let composer: ComposerState | null = null
  let title = "FreeHands"
  if (!pid) {
    const known = (projects || []).filter((p) => p.exists)
    page = {
      key: "pick",
      kind: "custom",
      content: (
        <div className="flex flex-col gap-4 pt-2">
          <h2 className="pr-52 font-head text-2xl font-semibold max-[760px]:pr-36">先选一个项目文件夹</h2>
          <p className="text-muted-foreground">
            FreeHands 会在你选的 git 仓库里干活：每个任务开一个分支，做完合并回仓库当前的分支。它的记录存在这个仓库的 .freehands
            文件夹里，不会出现在 git status 里。
          </p>
          {known.length > 0 && (
            <ul className="divide-y overflow-hidden rounded-xl border">
              {known.map((p) => (
                <li key={p.id}>
                  <button type="button" onClick={() => go(p.id, null)} className="flex w-full flex-col px-4 py-3 text-left hover:bg-muted">
                    <span className="font-medium">{p.name}</span>
                    <span className="font-mono text-xs break-all text-muted-foreground">{p.path}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          <Button className="self-start" onClick={() => setPicking(true)}>
            打开文件夹…
          </Button>
        </div>
      ),
    }
    kept = []
  } else if (!rid) {
    page = { key: "intro", kind: "intro" }
    composer = { mode: "new" }
    title = "新需求"
  } else if (!shown) {
    page = { key: "blank", kind: "blank" }
    title = summary ? headline(summary.text) : ""
  } else {
    page = deskOf(shown).page
    composer = shown.composer
    title = headline(shown.requirement.text)
  }
  const chip = summary ? requirementChip(summary) : null
  // nothing is animated across a change of requirement, or while one is still loading
  const session = `${pid}/${rid}/${rid && !shown ? "loading" : "ready"}`

  return (
    <div className="flex h-dvh overflow-hidden">
      <Sidebar
        projects={projects || []}
        project={project}
        requirements={pid ? list?.requirements || [] : []}
        selected={rid}
        running={!!list?.running}
        error={trouble || list?.error || null}
        dark={dark}
        onOpenProject={(id) => go(id, null)}
        onPickFolder={() => setPicking(true)}
        onNew={() => go(pid, null)}
        onSelect={(id) => go(pid, id)}
        onToggleTheme={toggleTheme}
        className={cn("max-[760px]:fixed max-[760px]:inset-y-0 max-[760px]:left-0 max-[760px]:z-40 max-[760px]:shadow-lg", !menu && "max-[760px]:hidden")}
      />
      {menu && <button type="button" aria-label="收起需求列表" className="fixed inset-0 z-30 bg-black/40 min-[761px]:hidden" onClick={() => setMenu(false)} />}

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-3 border-b px-6 max-[760px]:px-3">
          <Button variant="ghost" size="icon" className="min-[761px]:hidden" aria-label="需求列表" onClick={() => setMenu(true)}>
            <Menu aria-hidden="true" />
          </Button>
          <h1 className="min-w-0 truncate font-head text-base font-semibold" title={shown?.requirement.text}>
            {title}
          </h1>
          {rid && chip && <StatusChip label={chip[0]} tone={chip[1]} className="shrink-0" />}
          <span className="flex-1" />
          {rid && (
            <Button
              variant="ghost"
              size="sm"
              aria-expanded={showLog}
              className={cn("shrink-0", showLog && "bg-muted")}
              onClick={() => setShowLog(!showLog)}
            >
              <PanelRight aria-hidden="true" />
              工作记录
            </Button>
          )}
        </header>

        {reading && rid ? (
          <BookletReader title={title} kept={kept} onClose={() => setReading(false)} />
        ) : (
          // The desk takes whatever height the composer leaves. In a window too short for both, the
          // two scroll together: the pad must never slide over what the person is typing into.
          <div className="min-h-0 flex-1 overflow-y-auto px-6 pt-4 pb-6 max-[760px]:px-3 max-[760px]:pb-3">
            <div className="mx-auto flex min-h-full w-full max-w-[760px] min-w-0 flex-col gap-5">
              <Desk
                session={session}
                page={page}
                kept={kept}
                working={composer?.mode === "working"}
                aborted={shown?.requirement.status === "aborted"}
                dark={dark}
                onOpenBooklet={() => setReading(true)}
              />
              {composer && <Composer state={composer} draft={draft} onDraft={setDraft} actions={actions} />}
            </div>
          </div>
        )}
      </main>

      {showLog && rid && (
        <>
          <button type="button" aria-label="关闭工作记录" className="fixed inset-0 z-30 bg-black/40 min-[1100px]:hidden" onClick={() => setShowLog(false)} />
          <aside
            aria-label="工作记录"
            className="fixed inset-y-0 right-0 z-40 w-[min(26rem,92vw)] border-l bg-sidebar shadow-lg min-[1100px]:static min-[1100px]:z-auto min-[1100px]:w-[26rem] min-[1100px]:shrink-0 min-[1100px]:shadow-none"
          >
            <WorkLog items={shown?.log ?? null} onClose={() => setShowLog(false)} />
          </aside>
        </>
      )}

      {picking && (
        <FolderPicker
          onClose={() => setPicking(false)}
          onOpened={(opened) => {
            setPicking(false)
            api.projects().then(setProjects).catch(() => undefined)
            setProjects((prev) => (prev && !prev.some((p) => p.id === opened.id) ? [...prev, { ...opened, exists: true }] : prev))
            go(opened.id, null)
          }}
        />
      )}
    </div>
  )
}
