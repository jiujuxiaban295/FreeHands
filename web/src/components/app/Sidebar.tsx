import { ChevronsUpDown, Folder, Moon, Plus, Sun } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { requirementChip } from "@/lib/format"
import type { Project, ReqSummary } from "@/lib/types"
import { cn } from "@/lib/utils"

import { Logo } from "./Logo"
import { StatusChip } from "./StatusChip"

interface Props {
  projects: Project[]
  project: Project | null
  requirements: ReqSummary[]
  selected: string | null
  running: boolean
  error: string | null
  dark: boolean
  onOpenProject: (id: string) => void
  onPickFolder: () => void
  onNew: () => void
  onSelect: (rid: string) => void
  onToggleTheme: () => void
  className?: string
}

export function Sidebar(p: Props) {
  const known = p.projects.filter((x) => x.exists)
  return (
    <aside aria-label="需求" className={cn("flex w-64 shrink-0 flex-col gap-3 border-r bg-sidebar p-3", p.className)}>
      <div className="flex h-10 items-center gap-2 px-1">
        <Logo />
        <span className="font-head text-base font-semibold">FreeHands</span>
      </div>

      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            className="flex h-12 w-full items-center gap-2.5 rounded-md border bg-background px-2 text-left shadow-xs hover:bg-muted"
          >
            <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-muted">
              <Folder className="size-4" aria-hidden="true" />
            </span>
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="truncate font-medium">{p.project ? p.project.name : "选一个项目"}</span>
              {p.project && (
                <span className="truncate font-mono text-xs text-muted-foreground [direction:rtl]">
                  <bdi>{p.project.path}</bdi>
                </span>
              )}
            </span>
            <ChevronsUpDown className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-(--radix-dropdown-menu-trigger-width) min-w-60">
          {known.length === 0 && <p className="px-2 py-1.5 text-xs text-muted-foreground">还没有打开过项目。</p>}
          {known.map((x) => (
            <DropdownMenuItem key={x.id} onSelect={() => p.onOpenProject(x.id)} className="flex-col items-start gap-0">
              <span className={cn("font-medium", p.project?.id === x.id && "text-primary")}>{x.name}</span>
              <span className="w-full truncate font-mono text-xs text-muted-foreground [direction:rtl]">
                <bdi>{x.path}</bdi>
              </span>
            </DropdownMenuItem>
          ))}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={p.onPickFolder}>打开文件夹…</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      {p.project && (
        <Button variant="outline" className="w-full" onClick={p.onNew}>
          <Plus aria-hidden="true" />
          新需求
        </Button>
      )}

      <nav aria-label="需求列表" className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto">
        {p.project && p.requirements.length > 0 && (
          <div className="px-2 pt-2 pb-1 text-xs font-medium text-muted-foreground">需求</div>
        )}
        {p.requirements.map((r) => {
          const [label, tone] = requirementChip(r)
          const on = r.id === p.selected
          return (
            <button
              key={r.id}
              type="button"
              aria-current={on ? "true" : undefined}
              onClick={() => p.onSelect(r.id)}
              className={cn(
                "flex w-full flex-col items-start gap-1.5 rounded-md p-2 text-left hover:bg-muted",
                on && "bg-hover font-medium hover:bg-hover"
              )}
            >
              <span className="w-full truncate">{r.text.replace(/\s+/g, " ")}</span>
              <StatusChip label={label} tone={tone} />
            </button>
          )
        })}
      </nav>

      <div className="flex items-center gap-2 border-t pt-2">
        {p.error ? (
          <p role="alert" className="min-w-0 flex-1 pl-1 text-xs text-bad">
            {p.error}
          </p>
        ) : p.running ? (
          <p className="flex min-w-0 flex-1 items-center gap-1.5 pl-1 text-xs whitespace-nowrap text-muted-foreground">
            <span className="size-1.5 rounded-full bg-act" aria-hidden="true" />
            FreeHands 正在工作
          </p>
        ) : (
          <span className="flex-1" />
        )}
        <Button variant="ghost" size="sm" onClick={p.onToggleTheme} aria-label="切换深色或浅色主题" aria-pressed={!p.dark}>
          {p.dark ? <Sun aria-hidden="true" /> : <Moon aria-hidden="true" />}
          {p.dark ? "浅色" : "深色"}
        </Button>
      </div>
    </aside>
  )
}
