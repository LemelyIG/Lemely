/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { CANCEL_WINDOW_MS } from "./confirmMachine"
import type { ConfirmCopy } from "./confirmCopy"
import { ignoreRepeat } from "./CountdownConfirmDialog"
import "./confirm.css"

/*
 * The 10 s in which a confirmed production write can still be called off, then
 * what became of it. Unlike the app's toasts it never pauses on hover: the
 * window is a promise about when the request goes. Escape cancels too. Screen
 * readers hear the countdown at 10, 5 and 0 only; the drain bar is decorative.
 */

/** What the live region says while the window runs: changes at 10, 5 and 0 only. */
export function windowAnnouncement(copy: ConfirmCopy, msLeft: number): string {
  const seconds = Math.ceil(Math.max(0, msLeft) / 1000)
  if (seconds > 5) return copy.windowText(10)
  return seconds > 0 ? copy.windowText(5) : copy.nowText
}

/** Escape calls the window off; a held Escape counts once. */
export function cancelOnEscape(onCancel: () => void) {
  return (event: Pick<KeyboardEvent, "key" | "repeat">) => {
    if (event.key === "Escape" && !event.repeat) onCancel()
  }
}

interface CancelWindowToastProps {
  text: string
  /** The live region's words; announced when they change. */
  announce: string
  /** Set while the window runs: shows the drain bar and the Cancel button. */
  msLeft?: number
  onCancel?(): void
  onCheck?(): void
  checking?: boolean
  onDismiss?(): void
  /** The dismiss button's words; "Dismiss" unless the screen says more. */
  dismissLabel?: string
}

export function CancelWindowToast({ text, announce, msLeft, onCancel, onCheck, checking, onDismiss, dismissLabel = "Dismiss" }: CancelWindowToastProps) {
  const running = msLeft !== undefined && onCancel !== undefined
  const cancel = useRef<HTMLButtonElement>(null)
  // The live region mounts empty and is filled after: words present at insertion are often not read.
  const [said, setSaid] = useState("")
  useEffect(() => setSaid(announce), [announce])

  useEffect(() => {
    if (!running) return
    const onKey = cancelOnEscape(onCancel)
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [running, onCancel])

  // Runs after the countdown dialog's cleanup hands focus back, so Cancel keeps it.
  useEffect(() => {
    if (running) cancel.current?.focus()
  }, [running])

  return (
    <div className="lm-win fixed inset-x-4 bottom-4 z-toast mx-auto flex max-w-[480px] items-center gap-3 rounded-lg px-4 py-3 text-body-sm">
      <p className="m-0 min-w-0 flex-1">{text}</p>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {said}
      </p>
      {running ? (
        <button ref={cancel} type="button" className="lm-win-action" onClick={onCancel} onKeyDown={ignoreRepeat}>
          Cancel
        </button>
      ) : null}
      {onCheck ? (
        <button type="button" className="lm-win-action" onClick={onCheck} disabled={checking} aria-busy={checking || undefined}>
          {checking ? "Checking…" : "Check again"}
        </button>
      ) : null}
      {onDismiss ? (
        <button type="button" className="lm-win-action" onClick={onDismiss}>
          {dismissLabel}
        </button>
      ) : null}
      {running ? (
        <span className="lm-win-drain" aria-hidden="true">
          <i style={{ transform: `scaleX(${Math.max(0, msLeft) / CANCEL_WINDOW_MS})` }} />
        </span>
      ) : null}
    </div>
  )
}
