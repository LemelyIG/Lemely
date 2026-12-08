/* Hallmark · pre-emit critique: P4 H3 E4 S4 R4 V3 */
import { useId, useState } from "react"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { Textarea } from "@/components/ui/textarea"
import { CHALLENGE_RETRY_LABEL, CHALLENGE_RETRY_PENDING_LABEL } from "./challengeFlow"
import { REASON_MAX_CHARS, canSend, reasonCounter, reasonLength } from "./resultModel"

export interface ChallengeSheetViewProps {
  open: boolean
  title: string
  subtitle: string
  minChars: number
  needsTick: boolean
  pending: boolean
  error: string | null
  /** The send failed or may still land: the draft is read-only and the one action is Try again. */
  unresolved: boolean
  reason: string
  ticked: boolean
  countId: string
  onReason: (value: string) => void
  onTick: (value: boolean) => void
  onCancel: () => void
  onSend: (reason: string, ticked: boolean) => void
  onRetry: () => void
  onReturnFocus: () => void
}

/*
 * Mock #sheet. When a send's outcome is not known (`unresolved`) the draft is kept but read-only, the
 * message is a note rather than a red error (nothing is known to have failed), Send is replaced by
 * "Try again" (it reads the paper before it posts, once per press), and Cancel becomes Close: it can be dismissed and reopened.
 * While a send is in flight the sheet cannot be dismissed (Escape, scrim and Cancel are all
 * inert), so a second send and a hidden failure are both impossible. The counter is described-by, not a
 * live region: it changes on every key, and a live region would announce each one. The API refuses a reason
 * over 1000 characters, so the counter shows that limit and Send is off past it; nothing truncates a paste.
 */
export function ChallengeSheetView({
  open, title, subtitle, minChars, needsTick, pending, error, unresolved, reason, ticked, countId,
  onReason, onTick, onCancel, onSend, onRetry, onReturnFocus,
}: ChallengeSheetViewProps) {
  const length = reasonLength(reason)
  const over = length > REASON_MAX_CHARS
  const ready = canSend(length, minChars, needsTick, ticked) && !pending && !unresolved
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
        {/* The kit field, its label kept for assistive technology only (the title and subtitle say what to
            write). `s1-why` is the mock's field; its read-only rule makes a kept draft read as held text. */}
        <Textarea
          label="Justification"
          labelClassName="sr-only"
          value={reason}
          onChange={(e) => onReason(e.target.value)}
          autoComplete="off"
          autoFocus={!unresolved}
          readOnly={unresolved}
          aria-describedby={unresolved ? undefined : countId}
          aria-invalid={over || undefined}
          placeholder="Tell your marker why this answer deserves more. Be specific."
          className="s1-why"
        />
        {/* The count belongs to the field it measures, so it sits under it; bdi keeps "12/20" in order under RTL. */}
        {unresolved ? null : (
          <span id={countId} className="s1-count" data-over={over || undefined}>
            <bdi>{reasonCounter(length, minChars)}</bdi>
          </span>
        )}
        {needsTick ? (
          <Checkbox
            label="I have compared my answer with the mark scheme."
            checked={ticked}
            disabled={unresolved}
            onChange={(e) => onTick(e.target.checked)}
            className="items-start"
          />
        ) : null}
        {error ? (
          <p
            role={unresolved ? "status" : "alert"}
            className={
              unresolved
                ? "rounded-lg bg-tertiary-container px-3 py-2 text-body-sm text-on-tertiary-container"
                : "text-body-sm text-error"
            }
          >
            {error}
          </p>
        ) : null}
        <div className="flex gap-2">
          <Button variant="secondary" className="flex-1" disabled={pending} onClick={onCancel}>
            {unresolved ? "Close" : "Cancel"}
          </Button>
          {unresolved ? (
            <Button variant="primary" className="flex-[2]" autoFocus loading={pending} onClick={onRetry}>
              {pending ? CHALLENGE_RETRY_PENDING_LABEL : CHALLENGE_RETRY_LABEL}
            </Button>
          ) : (
            <Button
              variant="primary"
              className="flex-[2]"
              disabled={!ready}
              loading={pending}
              onClick={() => onSend(reason.trim(), ticked)}
            >
              {pending ? "Sending…" : "Send challenge"}
            </Button>
          )}
        </div>

      </SheetContent>
    </Sheet>
  )
}

/* Owns what the student has typed. Mounted only while the sheet is up, so a closed sheet forgets it, except
   a draft whose send is unresolved: that comes back in as `draft` and is shown as it was sent. */
export function ChallengeSheet({
  draft,
  ...props
}: Omit<ChallengeSheetViewProps, "reason" | "ticked" | "countId" | "onReason" | "onTick"> & {
  draft: { reason: string; ticked: boolean } | null
}) {
  const [reason, setReason] = useState(draft?.reason ?? "")
  const [ticked, setTicked] = useState(draft?.ticked ?? false)
  const countId = useId()
  return (
    <ChallengeSheetView {...props} reason={reason} ticked={ticked} countId={countId} onReason={setReason} onTick={setTicked} />
  )
}
