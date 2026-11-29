import { Chip } from "@/components/ui/chip"
import type { Tone } from "@/lib/format"
import { cn } from "@/lib/utils"

// One status, in plain words, with a dot. Amber is kept for "waiting on you".
const TONE: Record<Tone, string> = {
  wait: "border-wait-bd bg-wait-bg text-wait",
  act: "border-act-bd bg-act-bg text-act",
  done: "border-done-bd bg-done-bg text-done",
  bad: "border-bad-bd bg-bad-bg text-bad",
  mute: "text-muted-foreground",
}

export function StatusChip({ label, tone, className }: { label: string; tone: Tone; className?: string }) {
  if (!label) return null
  return (
    <Chip variant="outline" size="sm" className={cn("gap-1.5", TONE[tone], className)}>
      <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
      {label}
    </Chip>
  )
}
