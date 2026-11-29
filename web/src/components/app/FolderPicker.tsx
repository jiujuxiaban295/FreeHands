import { CornerLeftUp, Folder } from "lucide-react"
import * as React from "react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { api } from "@/lib/api"
import type { FolderInfo, Project } from "@/lib/types"

// A browser cannot read local folders, so the server lists them and the person walks down to the
// repository FreeHands should work in.

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function FolderPicker({ onClose, onOpened }: { onClose: () => void; onOpened: (project: Project) => void }) {
  const [path, setPath] = React.useState("")
  const [info, setInfo] = React.useState<FolderInfo | null>(null)
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)

  const go = React.useCallback(async (to?: string) => {
    setError(null)
    try {
      const found = await api.folder(to)
      setInfo(found)
      setPath(found.path)
    } catch (e) {
      setError(message(e))
    }
  }, [])

  // starts in the home folder
  React.useEffect(() => {
    void go()
  }, [go])

  const launch = async () => {
    setBusy(true)
    setError(null)
    try {
      onOpened(await api.openFolder(path))
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  const here = !info
    ? ""
    : info.project
      ? "这个文件夹已经是 FreeHands 项目。"
      : info.git
        ? "这是一个 git 仓库。"
        : info.empty
          ? "空文件夹：会在这里新建一个 git 仓库。"
          : "这个文件夹还不是 git 仓库。"
  const row = "flex h-10 w-full items-center gap-2.5 px-3 text-left hover:bg-muted"

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg" showCloseButton={false}>
        <DialogHeader>
          <DialogTitle className="font-head">选一个项目文件夹</DialogTitle>
          <DialogDescription>FreeHands 会在这个 git 仓库里干活：每个任务一个分支，做完合并回它当前的分支。</DialogDescription>
        </DialogHeader>
        <form
          className="flex min-w-0 flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault()
            void launch()
          }}
        >
          <div className="flex gap-2">
            <Input
              aria-label="文件夹路径"
              spellCheck={false}
              value={path}
              onChange={(e) => setPath(e.target.value)}
              className="flex-1 font-mono text-[13px]"
            />
            <Button type="button" variant="outline" onClick={() => void go(path)}>
              前往
            </Button>
          </div>
          <p className="min-h-5 text-[13px] text-muted-foreground">{here}</p>
          <ul className="max-h-[45vh] divide-y overflow-y-auto rounded-md border">
            {info?.parent && (
              <li>
                <button type="button" className={row} onClick={() => void go(info.parent!)}>
                  <CornerLeftUp className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                  上一级
                </button>
              </li>
            )}
            {(info?.dirs || []).map((d) => (
              <li key={d.path}>
                <button type="button" className={row} onClick={() => void go(d.path)}>
                  <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{d.name}</span>
                  {d.project ? (
                    <Badge variant="outline">FreeHands 项目</Badge>
                  ) : d.git ? (
                    <Badge variant="outline" className="text-muted-foreground">
                      git 仓库
                    </Badge>
                  ) : null}
                </button>
              </li>
            ))}
          </ul>
          {error && (
            <p role="alert" className="text-xs text-bad">
              {error}
            </p>
          )}
          <div className="flex items-center gap-2">
            <Button type="button" variant="outline" onClick={onClose}>
              取消
            </Button>
            <span className="flex-1" />
            <Button type="submit" disabled={busy || !path}>
              在这里启动
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}
