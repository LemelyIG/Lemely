/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { ReactNode } from "react"
import { PageHeading } from "@/components/ui/page-heading"
import { Icon } from "./scanIcons"
import { iconLight } from "./styles"

/** The scan flow's in-page bar (mock `.abar`): optional back or close, the page's one h1, optional download. */
export function AppBar({ title, sub, onBack, backLabel = "Back", onDownload, closeIcon = false, trailing, actions, disabled = false }: {
  title: string
  sub?: string
  onBack?: () => void
  backLabel?: string
  onDownload?: () => void
  closeIcon?: boolean
  trailing?: ReactNode
  /** Icon buttons after the download button, on every width. */
  actions?: ReactNode
  /** Turn the back and download buttons off, for a screen that is busy. */
  disabled?: boolean
}) {
  return (
    <div className="flex items-center gap-2 px-4 py-3.5">
      {onBack ? (
        <button type="button" className={iconLight} aria-label={backLabel} onClick={onBack} disabled={disabled}>
          {closeIcon ? <Icon.Close /> : <Icon.Back className="rtl:-scale-x-100" />}
        </button>
      ) : null}
      <div className="min-w-0 flex-1">
        <PageHeading repeatsTitle={false} className="text-xl font-extrabold leading-[1.2] text-balance">{title}</PageHeading>
        {sub ? <span className="font-mono text-xs font-semibold text-on-surface-variant">{sub}</span> : null}
      </div>
      {onDownload ? (
        <button type="button" className={`${iconLight} ${trailing ? "tablet:hidden" : ""}`} aria-label="Download scan as PDF" onClick={onDownload} disabled={disabled}>
          <Icon.Download />
        </button>
      ) : null}
      {actions}
      {trailing}
    </div>
  )
}
