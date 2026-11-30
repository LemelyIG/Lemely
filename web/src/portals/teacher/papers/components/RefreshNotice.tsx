/* Hallmark · pre-emit critique: P3 H3 E4 S3 R4 V3 */
import { Button } from "@/components/ui/button"

/** Shown alongside previously loaded content when its refresh fails. */
export function RefreshNotice({ retry, pending }: { retry: () => unknown; pending: boolean }) {
  return (
    <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-surface-container-low px-4 py-3 text-body-sm text-on-surface">
      <p>Couldn't refresh. Showing the last loaded information.</p>
      <Button variant="secondary" disabled={pending} onClick={() => retry()}>
        {pending ? "Trying again…" : "Try again"}
      </Button>
    </div>
  )
}
