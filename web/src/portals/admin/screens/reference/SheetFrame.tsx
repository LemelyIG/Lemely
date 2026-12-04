/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { ReactNode } from "react"
import { X } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { EnvPill } from "@/components/ui/env-pill"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"

interface SheetFrameProps {
  open: boolean
  /** Asked to close by the close button, Escape or the scrim. */
  onClose: () => void
  closeLabel: string
  /** A small note above the title row, such as a changeset's number. */
  note?: ReactNode
  title: ReactNode
  description?: ReactNode
  children: ReactNode
  /** Stays in view under the scrolling body. */
  footer?: ReactNode
}

/**
 * The right-hand sheet every reference data panel opens in. It names the
 * environment, because its scrim covers the console's own environment bar.
 */
export function SheetFrame({ open, onClose, closeLabel, note, title, description, children, footer }: SheetFrameProps) {
  return (
    <Sheet open={open} onOpenChange={(next) => !next && onClose()}>
      {open ? (
        <SheetContent side="right" showCloseButton={false} className="w-full gap-0 p-0 sm:max-w-[560px]">
          <div className="flex items-center justify-between gap-2 border-b border-outline-variant p-3 ps-5">
            <span className="font-mono text-[12px] text-on-surface-variant">{note}</span>
            <span className="flex items-center gap-2">
              <EnvPill />
              <Button variant="ghost" aria-label={closeLabel} className="min-h-11 min-w-11" onClick={onClose}>
                <X size={18} aria-hidden />
              </Button>
            </span>
          </div>
          <div className="flex flex-1 flex-col gap-5 overflow-y-auto p-5">
            <div className="flex flex-col gap-1.5">
              <SheetTitle className="m-0 text-display-sm">{title}</SheetTitle>
              {description ? <SheetDescription className="m-0 text-body-sm text-on-surface-variant">{description}</SheetDescription> : null}
            </div>
            {children}
          </div>
          {footer ? <div className="flex flex-col gap-3 border-t border-outline-variant p-4 ps-5">{footer}</div> : null}
        </SheetContent>
      ) : null}
    </Sheet>
  )
}
