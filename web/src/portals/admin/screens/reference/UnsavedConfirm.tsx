/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef } from "react"
import { Button } from "@/components/ui/button"
import type { UnsavedGuard } from "./useUnsaved"

interface UnsavedConfirmProps {
  guard: UnsavedGuard
  question: string
  stayLabel: string
  leaveLabel: string
}

/**
 * The question a sheet asks before unsaved work goes. Inside the sheet, so the
 * sheet's focus trap keeps it reachable; focus lands on staying, so a held key
 * or a second Escape never answers it.
 */
export function UnsavedConfirm({ guard, question, stayLabel, leaveLabel }: UnsavedConfirmProps) {
  const stay = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (guard.asking) stay.current?.focus()
  }, [guard.asking])
  if (!guard.asking) return null
  return (
    <div role="alert" className="flex flex-col gap-3 rounded-inner bg-surface-container-highest p-3.5 text-on-surface">
      <p className="m-0 text-body-sm font-semibold">{question}</p>
      <div className="flex flex-wrap gap-2">
        <Button ref={stay} variant="primary" size="sm" onClick={guard.stay}>
          {stayLabel}
        </Button>
        <Button variant="ghost" size="sm" onClick={guard.confirm}>
          {leaveLabel}
        </Button>
      </div>
    </div>
  )
}
