/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { useUploadQueue, type QueuedSummary } from "@/lib/offline/useUploadQueue"
import { queueBannerText, queueFailedText, removeFailedCopy } from "@/lib/scan/queueCopy"
import { Icon } from "./scanIcons"

/*
 * The app-wide "N papers waiting to send" strip (keep-list K23, K25; mock: "Shown as a banner
 * elsewhere in the app too"). Split like `OfflineBannerView`: the view takes the counts, so the
 * strips can be looked at and tested without IndexedDB; `QueuedUploadsBanner` is the one the
 * student shell mounts, and mounting it is what drains the queue from any page.
 *
 * Two strips. Waiting papers send on their own, so that one is a polite `role="status"` with one
 * nudge. A paper that has stopped retrying is never deleted for it: it gets its own
 * `role="alert"` strip, where the student sends it again or removes it. The scan screen lists its
 * own waiting uploads, so `hideWaiting` drops that strip there; a failed paper shows on every
 * page, because nothing else does.
 *
 * No horizontal margin: it sits inside the shell's `<main>`, which already pads the page. The
 * bottom margin lives on each strip so "nothing queued" leaves no footprint. No dismiss: a queued
 * paper should not disappear from view before it sends.
 */
const stripButton =
  "min-h-11 flex-none rounded-button bg-surface-container-lowest px-3.5 text-sm font-bold transition-transform duration-150 ease-out motion-safe:active:scale-[.97]"

export function QueuedUploadsBannerView({
  count,
  onRetry,
  sending = false,
  hideWaiting = false,
  failedCount = 0,
  onRetryFailed,
  onRemoveFailed,
}: {
  count: number
  onRetry: () => void
  sending?: boolean
  hideWaiting?: boolean
  failedCount?: number
  onRetryFailed?: () => void
  onRemoveFailed?: () => void
}) {
  const text = hideWaiting ? null : queueBannerText(count)
  const failedText = queueFailedText(failedCount)
  return (
    <>
      {failedText ? (
        // Wraps: at 320px the sentence and two 44px buttons do not fit one line.
        <div role="alert" className="mb-4 flex flex-wrap items-center justify-end gap-x-3 gap-y-1 rounded-inner bg-error-container py-1.5 ps-3.5 pe-1.5">
          {/* bdi: under dir="rtl" the leading count would otherwise jump to the far end of the sentence. */}
          <p className="min-w-[9rem] flex-1 py-1.5 text-sm font-semibold text-pretty text-on-error-container"><bdi>{failedText}</bdi></p>
          <div className="flex flex-none gap-1.5">
            <button type="button" onClick={onRetryFailed} className={`${stripButton} text-primary`}>Try again</button>
            <button type="button" onClick={onRemoveFailed} className={`${stripButton} text-error`}>Remove</button>
          </div>
        </div>
      ) : null}
      {text ? (
        <div role="status" className="mb-4 flex items-center gap-3 rounded-inner bg-primary-container py-1.5 ps-3.5 pe-1.5">
          <Icon.WifiOff width={20} height={20} className="flex-none text-primary" />
          <p className="min-w-0 flex-1 text-sm font-semibold text-pretty text-primary"><bdi>{text}</bdi></p>
          <button
            type="button"
            onClick={onRetry}
            disabled={sending}
            className={`${stripButton} min-w-24 text-primary disabled:cursor-default disabled:active:scale-100`}
          >
            {sending ? "Sending…" : "Try now"}
          </button>
        </div>
      ) : null}
    </>
  )
}

/** Always mounted by the shell: hiding is a prop, so the queue hook underneath mounts once per session. */
export function QueuedUploadsBanner({ hideWaiting = false }: { hideWaiting?: boolean }) {
  const { count, failedCount, entries, retry, retryFailed, removeFailed } = useUploadQueue()
  // The hook re-reads the queue (a new `entries` array) whenever a drain finishes, so "sending"
  // is simply "the list has not been re-read since the tap". Derived, so no effect to clean up.
  const [tappedAt, setTappedAt] = useState<QueuedSummary[] | null>(null)
  // The ids stay after the modal closes, so its copy does not change while it animates out.
  const [removal, setRemoval] = useState<{ ids: string[]; open: boolean }>({ ids: [], open: false })
  const onRetry = () => {
    setTappedAt(entries)
    retry()
  }
  const closeConfirm = () => setRemoval((shown) => ({ ...shown, open: false }))
  return (
    <>
      <QueuedUploadsBannerView
        count={count}
        onRetry={onRetry}
        sending={tappedAt === entries}
        hideWaiting={hideWaiting}
        failedCount={failedCount}
        onRetryFailed={retryFailed}
        onRemoveFailed={() => setRemoval({ ids: entries.filter((entry) => entry.failed).map((entry) => entry.id), open: true })}
      />
      <ConfirmModal
        open={removal.open && removal.ids.length > 0}
        {...removeFailedCopy(removal.ids.length)}
        confirmLabel="Remove"
        onConfirm={() => {
          removeFailed(removal.ids)
          closeConfirm()
        }}
        onCancel={closeConfirm}
      />
    </>
  )
}
