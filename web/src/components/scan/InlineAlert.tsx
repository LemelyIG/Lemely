/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { ReactNode } from "react"

/** An in-flow notice inside a scan screen (mock `.inl`): a sentence, an optional second line, one optional action. */
export function InlineAlert({ children, sub, action, tone = "error" }: {
  children: ReactNode
  sub?: string
  action?: { label: string; onClick: () => void }
  tone?: "error" | "info"
}) {
  const bg = tone === "error" ? "bg-error-container" : "bg-primary-container"
  const fg = tone === "error" ? "text-on-error-container" : "text-primary"
  return (
    // Only a problem interrupts a screen reader; neutral news waits its turn.
    <div role={tone === "error" ? "alert" : "status"} className={`flex items-center gap-3 rounded-inner px-3.5 py-3 ${bg}`}>
      <p className={`flex-1 text-sm font-semibold leading-[1.35] ${fg}`}>
        {children}
        {sub ? <span className="mt-0.5 block text-dense font-medium leading-[1.4] opacity-85">{sub}</span> : null}
      </p>
      {action ? (
        <button type="button" onClick={action.onClick} className="min-h-11 flex-none rounded-button bg-surface-container-lowest px-3.5 text-sm font-bold text-primary transition-transform duration-150 ease-out motion-safe:active:scale-[.97]">
          {action.label}
        </button>
      ) : null}
    </div>
  )
}
