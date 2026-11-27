import { useState } from "react"
import { useUploadQueue, type QueuedSummary } from "@/lib/offline/useUploadQueue"
import { queueBannerText } from "@/lib/scan/queueCopy"
import { Icon } from "./scanIcons"

/*
 * The app-wide "N papers waiting to send" strip (keep-list K23, K25; mock: "Shown as a banner
 * elsewhere in the app too"). Split like `OfflineBannerView`: the view takes the count, so the
 * strip can be looked at and tested without IndexedDB; `QueuedUploadsBanner` is the one the
 * student shell mounts, and mounting it is what drains the queue from any page.
 *
 * No horizontal margin: it sits inside the shell's `<main>`, which already pads the page. The
 * bottom margin lives on the root so "nothing queued" leaves no footprint. `role="status"`
 * (polite): a waiting upload is a fact of the moment, not an interruption. No dismiss: a queued
 * paper should not disappear from view before it sends.
 */
export function QueuedUploadsBannerView({ count, onRetry, sending = false }: { count: number; onRetry: () => void; sending?: boolean }) {
  const text = queueBannerText(count)
  if (!text) return null
  return (
    <div role="status" className="mb-4 flex items-center gap-3 rounded-inner bg-primary-container py-1.5 ps-3.5 pe-1.5">
      <Icon.WifiOff width={20} height={20} className="flex-none text-primary" />
      {/* bdi: under dir="rtl" the leading count would otherwise jump to the far end of the sentence. */}
      <p className="min-w-0 flex-1 text-sm font-semibold text-pretty text-primary"><bdi>{text}</bdi></p>
      <button
        type="button"
        onClick={onRetry}
        disabled={sending}
        className="min-h-11 min-w-24 flex-none rounded-button bg-surface-container-lowest px-3.5 text-sm font-bold text-primary transition-transform duration-150 ease-out motion-safe:active:scale-[.97] disabled:cursor-default disabled:active:scale-100"
      >
        {sending ? "Sending…" : "Try now"}
      </button>
    </div>
  )
}

export function QueuedUploadsBanner() {
  const { count, entries, retry } = useUploadQueue()
  // The hook re-reads the queue (a new `entries` array) whenever a drain finishes, so "sending"
  // is simply "the list has not been re-read since the tap". Derived, so no effect to clean up.
  const [tappedAt, setTappedAt] = useState<QueuedSummary[] | null>(null)
  const onRetry = () => {
    setTappedAt(entries)
    retry()
  }
  return <QueuedUploadsBannerView count={count} onRetry={onRetry} sending={tappedAt === entries} />
}
