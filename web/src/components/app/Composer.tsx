import * as React from "react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group"
import type { ComposerState } from "@/lib/types"

// Where the person writes. Each mode says, before they type, what their words will be stored as:
// nothing they write is ever rephrased by a model.

export interface ComposerActions {
  submit: (text: string, research: boolean) => Promise<void>
  /** the person's turn in the conversation before the plan is approved, stored as typed */
  say: (text: string) => Promise<void>
  /** "stop asking, plan with what you have" */
  start: () => Promise<void>
  approve: () => Promise<void>
  answer: (decision: string, choice: number, note: string, check: string) => Promise<void>
  accept: (note: string) => Promise<void>
  rework: (note: string) => Promise<void>
  run: () => Promise<void>
  startNew: () => void
}

interface Props {
  state: ComposerState
  draft: string
  onDraft: (text: string) => void
  actions: ComposerActions
}

const B = ({ children }: { children: React.ReactNode }) => <b className="font-semibold text-foreground">{children}</b>

export function Composer({ state, draft, onDraft, actions }: Props) {
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [choice, setChoice] = React.useState(0)
  const [check, setCheck] = React.useState("")
  const [adding, setAdding] = React.useState(false)
  // design 5.11: the person decides, for each requirement, whether to look for existing work first
  const [research, setResearch] = React.useState(false)

  // a different question starts from its first option, with no extra requirement
  React.useEffect(() => {
    setChoice(0)
    setCheck("")
    setAdding(false)
    setError(null)
  }, [state.mode, state.decision])

  const act = async (fn: () => Promise<void>, clears = true) => {
    setBusy(true)
    setError(null)
    try {
      await fn()
      if (clears) onDraft("")
    } catch (e) {
      // the draft stays, so nothing the person typed is lost
      setError("没有存进去：" + (e instanceof Error ? e.message : String(e)))
    } finally {
      setBusy(false)
    }
  }

  const area = (label: string, placeholder: string, rows: number) => (
    <textarea
      aria-label={label}
      rows={rows}
      placeholder={placeholder}
      value={draft}
      onChange={(e) => onDraft(e.target.value)}
      className="max-h-[40vh] min-h-9 w-full resize-y bg-transparent p-1 text-[15px] leading-[1.7] outline-none placeholder:text-muted-foreground"
    />
  )
  const card = (children: React.ReactNode, onSubmit: () => void) => (
    <form
      autoComplete="off"
      onSubmit={(e) => {
        e.preventDefault()
        onSubmit()
      }}
      className="flex flex-col gap-2 rounded-xl border bg-card p-3 shadow-sm"
    >
      {children}
      {error && (
        <p role="alert" className="px-1 text-xs text-bad">
          {error}
        </p>
      )}
    </form>
  )
  const caption = (children: React.ReactNode) => <p className="px-1 text-xs text-muted-foreground">{children}</p>
  const line = (text: string, button?: React.ReactNode) => (
    <div className="flex min-h-9 items-center gap-2 pb-1">
      <p className={"text-[13px] text-muted-foreground" + (button ? "" : " w-full text-center")}>{text}</p>
      {button && <span className="flex-1" />}
      {button}
      {error && (
        <p role="alert" className="text-xs text-bad">
          {error}
        </p>
      )}
    </div>
  )

  if (state.mode === "new") {
    return card(
      <>
        {caption(
          <>
            你写的这段话会原样存为<B>一条新需求</B>
          </>
        )}
        {area("新需求", "比如：给 pager.py 加一个按游标分页的函数，参数不合法时报错。", 3)}
        <div className="flex items-center gap-2">
          <label className="flex cursor-pointer select-none items-center gap-1.5 px-1 text-[13px] text-muted-foreground">
            <input
              type="checkbox"
              checked={research}
              onChange={(e) => setResearch(e.target.checked)}
              className="size-3.5 accent-[var(--ink-plan)]"
            />
            先上网找找有没有现成的可以借鉴
          </label>
          <span className="flex-1" />
          <Button type="submit" disabled={busy}>
            提交需求
          </Button>
        </div>
        {research && caption("拆计划之前会先上网搜一遍，搜索词根据你这段话来写，会发给 DeepSeek 的搜索服务。")}
      </>,
      () =>
        act(async () => {
          await actions.submit(draft, research)
          setResearch(false)
        })
    )
  }

  // "Start" stands beside the person's turn: stop asking, plan with what you have. They still approve the plan.
  const startButton = (
    <Button
      type="button"
      variant="outline"
      disabled={busy}
      title="别再问了，用现有的信息写计划。计划写好后仍然要你确认。"
      onClick={() => act(() => actions.start(), false)}
    >
      开始，别再问了
    </Button>
  )

  if (state.mode === "talk") {
    // Before the plan: FreeHands asked, the person answers in their own words (design 5.13).
    const send = () => {
      if (!draft.trim()) {
        setError("先写下你的回答；不想再被问，就点「开始，别再问了」")
        return
      }
      act(() => actions.say(draft))
    }
    return card(
      <>
        {caption(
          <>
            用你自己的话回答，会原样存为<B>你在这次对话里说的话</B>。不想再被问，点<B>开始，别再问了</B>：FreeHands
            会用现有的信息写计划，并把它替你做的假设写出来给你确认
          </>
        )}
        {area("你的回答", "直接写你的回答，几个问题可以一起答", 3)}
        <div className="flex items-center gap-2">
          {state.can_start && startButton}
          <span className="flex-1" />
          <Button type="submit" disabled={busy}>
            发送
          </Button>
        </div>
      </>,
      send
    )
  }

  if (state.mode === "approve") {
    // The plan is approved as shown, or the conversation goes on: nothing is added at approval any more.
    const object = () => {
      if (!draft.trim()) {
        setError("先写下哪里不同意、想怎么改，FreeHands 会按你的话重新写计划")
        return
      }
      act(() => actions.say(draft))
    }
    const approve = () => {
      if (draft.trim()) {
        setError("你写了话：想让 FreeHands 按它改计划，点「不同意，接着说」；想按现在的计划开工，先把这里清空")
        return
      }
      act(() => actions.approve())
    }
    return card(
      <>
        {caption(
          <>
            同意就点<B>确认，开工</B>。不同意或想补充，把话写在这里点<B>不同意，接着说</B>：你的话会原样存档，
            FreeHands 会按它重新写一份计划给你
          </>
        )}
        {area("不同意的地方", "哪里不同意、想补充什么，写在这里（同意就不用写）", 2)}
        <div className="flex items-center gap-2">
          <Button type="button" variant="outline" disabled={busy} onClick={object}>
            不同意，接着说
          </Button>
          <span className="flex-1" />
          <Button type="submit" disabled={busy}>
            确认，开工
          </Button>
        </div>
      </>,
      approve
    )
  }

  if (state.mode === "answer") {
    const options = state.options || []
    return card(
      <>
        {caption(
          <>
            选一个回答。想补充的话写在下面，会原样存为<B>你的附言</B>，后面干活的一方都能看到
          </>
        )}
        <RadioGroup aria-label="选项" value={String(choice)} onValueChange={(v) => setChoice(Number(v))} className="gap-1.5">
          {options.map((option, i) => (
            <label
              key={i}
              className="flex cursor-pointer items-center gap-2.5 rounded-md border px-3 py-2 has-[[data-state=checked]]:border-wait-bd has-[[data-state=checked]]:bg-wait-bg"
            >
              <RadioGroupItem value={String(i)} className="text-wait data-[state=checked]:border-wait" />
              {option}
            </label>
          ))}
        </RadioGroup>
        {area("附言", "可以补一句话（可选）", 1)}
        {adding && (
          <Input
            autoFocus
            aria-label="再加一条要求"
            placeholder="再加一条要求，原样存档，之后会按它检查"
            value={check}
            onChange={(e) => setCheck(e.target.value)}
          />
        )}
        <div className="flex items-center gap-2">
          {state.can_add_check && !adding && (
            <Button type="button" variant="outline" onClick={() => setAdding(true)}>
              再加一条要求
            </Button>
          )}
          <span className="flex-1" />
          <Button type="submit" disabled={busy}>
            回答
          </Button>
        </div>
      </>,
      () => act(() => actions.answer(state.decision || "", choice, draft, check))
    )
  }

  if (state.mode === "accept") {
    // The work is in your folder already: open it, then say yes, or say what is wrong (design 5.9).
    const sendBack = () => {
      if (!draft.trim()) {
        setError("先写下哪里不对，FreeHands 会原样存档，之后按它检查")
        return
      }
      act(() => actions.rework(draft))
    }
    return card(
      <>
        {caption(
          <>
            做好的东西已经在你的文件夹里了，打开看看。没问题点<B>可以</B>；哪里不对，直接写下来点<B>打回去改</B>，
            你写的话会原样存档，之后按它检查
          </>
        )}
        {area("哪里不对", "哪里不对，直接写（点「可以」时，这里写的话会作为验收的附言存档）", 2)}
        <div className="flex items-center gap-2">
          <Button type="button" variant="outline" disabled={busy} onClick={sendBack}>
            打回去改
          </Button>
          <span className="flex-1" />
          <Button type="submit" disabled={busy}>
            可以
          </Button>
        </div>
      </>,
      () => act(() => actions.accept(draft.trim()))
    )
  }

  if (state.mode === "working") {
    return line(
      state.can_start
        ? "FreeHands 在读你的需求，有要问的会停下来问你。"
        : "FreeHands 在干活。需要你确认或回答的时候，会停下来等你。",
      state.can_start ? startButton : undefined
    )
  }

  if (state.mode === "idle") {
    return line(
      "现在没有在跑。",
      <>
        {state.can_start && startButton}
        <Button disabled={busy} onClick={() => act(() => actions.run(), false)}>
          继续运行
        </Button>
      </>
    )
  }

  return line(
    state.status === "delivered" ? "这个需求已交付。" : "这个需求已终止。",
    <Button variant="outline" onClick={actions.startNew}>
      写新需求
    </Button>
  )
}
