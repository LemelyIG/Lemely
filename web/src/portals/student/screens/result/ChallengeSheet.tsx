/* Hallmark · pre-emit critique: P4 H3 E4 S4 R4 V3 */
import { useId, useState } from "react"
import { Button } from "@/components/ui/button"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { REASON_MAX_CHARS, canSend, reasonCounter, reasonLength } from "./resultModel"

export interface ChallengeSheetViewProps {
  open: boolean
  title: string
  subtitle: string
  minChars: number
  needsTick: boolean
  pending: boolean
  error: string | null
  reason: string
  ticked: boolean
  countId: string
  onReason: (value: string) => void
  onTick: (value: boolean) => void
  onCancel: () => void
  onSend: (reason: string, ticked: boolean) => void
  onReturnFocus: () => void
}

/*
 * Mock #sheet. While a send is in flight the sheet cannot be dismissed (Escape, scrim and Cancel are all
 * inert), so a second send and a hidden failure are both impossible. The counter is described-by, not a
 * live region: it changes on every key, and a live region would announce each one. The API refuses a reason
 * over 1000 characters, so the counter shows that limit and Send is off past it; nothing truncates a paste.
 */
export function ChallengeSheetView({
  open, title, subtitle, minChars, needsTick, pending, error, reason, ticked, countId,
  onReason, onTick, onCancel, onSend, onReturnFocus,
}: ChallengeSheetViewProps) {
  const length = reasonLength(reason)
  const over = length > REASON_MAX_CHARS
  const ready = canSend(length, minChars, needsTick, ticked) && !pending
  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next && !pending) onCancel()
      }}
    >
      <SheetContent
        side="adaptive"
        showCloseButton={false}
        nativeBodyClassName="grid gap-3 p-5"
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          onReturnFocus()
        }}
      >
        <SheetTitle className="s1-sheet-title">{title}</SheetTitle>
        <SheetDescription className="text-body-md text-on-surface-variant">{subtitle}</SheetDescription>
        <textarea
          value={reason}
          onChange={(e) => onReason(e.target.value)}
          autoComplete="off"
          autoFocus
          aria-label="Justification"
          aria-describedby={countId}
          aria-invalid={over || undefined}
          placeholder="Tell your marker why this answer deserves more. Be specific."
          className="s1-why"
        />
        {needsTick ? (
          <label className="flex items-start gap-2.5 text-body-md text-on-surface">
            <input
              type="checkbox"
              checked={ticked}
              onChange={(e) => onTick(e.target.checked)}
              className="s1-tick"
            />
            <span>I have compared my answer with the mark scheme.</span>
          </label>
        ) : null}
        {error ? (
          <p role="alert" className="text-body-sm text-error">
            {error}
          </p>
        ) : null}
        <div className="flex gap-2">
          <Button variant="secondary" className="flex-1" disabled={pending} onClick={onCancel}>
            Cancel
          </Button>
          <Button
            variant="primary"
            className="flex-[2]"
            disabled={!ready}
            loading={pending}
            onClick={() => onSend(reason.trim(), ticked)}
          >
            {pending ? "Sending…" : "Send challenge"}
          </Button>
        </div>
        <span id={countId} className="s1-count" data-over={over || undefined}>
          {reasonCounter(length, minChars)}
        </span>
      </SheetContent>
    </Sheet>
  )
}

/* Owns what the student has typed. Mounted only while the sheet is up, so a closed sheet forgets it. */
export function ChallengeSheet(
  props: Omit<ChallengeSheetViewProps, "reason" | "ticked" | "countId" | "onReason" | "onTick">,
) {
  const [reason, setReason] = useState("")
  const [ticked, setTicked] = useState(false)
  const countId = useId()
  return (
    <ChallengeSheetView {...props} reason={reason} ticked={ticked} countId={countId} onReason={setReason} onTick={setTicked} />
  )
}
