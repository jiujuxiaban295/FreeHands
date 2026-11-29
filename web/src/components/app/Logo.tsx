// The closed loop: plan, build, check, and the tick in the middle. Its inks follow the theme.
export function Logo({ size = 24 }: { size?: number }) {
  const arc = { fill: "none", strokeWidth: 5, strokeLinecap: "round" as const }
  return (
    <svg viewBox="0 0 48 48" width={size} height={size} aria-hidden="true" className="shrink-0">
      <path d="M24 8 A16 16 0 0 1 39.76 26.78" {...arc} stroke="var(--ink-plan)" />
      <path d="M37.86 32 A16 16 0 0 1 13.72 36.26" {...arc} stroke="var(--ink-impl)" />
      <path d="M10.14 32 A16 16 0 0 1 18.53 8.96" {...arc} stroke="var(--ink-rev)" />
      <path
        d="M18 24.5 L22.5 29 L30.5 19.5"
        fill="none"
        strokeWidth={3.5}
        strokeLinecap="round"
        strokeLinejoin="round"
        stroke="var(--ink-check)"
      />
    </svg>
  )
}
