/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { createAckFocus } from "./riskFocus"

export interface RiskFlagModel {
  reason: string
  summary: string
  acknowledged: boolean
}

/**
 * Every at-risk flag, acknowledged ones tagged and never hidden (S2, S3). The acknowledge call is the screen's:
 * `StudentDetail` owns the mutation and hands this banner its progress, so this file loads no data.
 */
export function RiskBanner({
  flags,
  onAcknowledge,
  pendingReason,
  error,
}: {
  flags: RiskFlagModel[]
  onAcknowledge?: (reason: string) => void
  /** The flag whose acknowledge call is in flight, if any. */
  pendingReason: string | null
  error: string | null
}) {
  const [focus] = useState(createAckFocus)
  useEffect(() => {
    if (error) focus.cancel()
  }, [error, focus])
  return (
    <section aria-label="At risk" className="grid gap-1 rounded-inner bg-error-container px-3.5 py-3">
      {flags.map((f) => (
        <div key={f.reason} className="flex items-center gap-3">
          <p className="min-w-0 flex-1 text-sm leading-[1.4] font-semibold text-on-error-container">At risk: {f.summary}</p>
          {f.acknowledged ? (
            <span ref={focus.claim(f.reason)} tabIndex={-1} className="inline-flex flex-none rounded-full">
              <Chip tone="neutral">Acknowledged</Chip>
            </span>
          ) : onAcknowledge ? (
            <Button
              size="sm"
              variant="secondary"
              className="flex-none border-0 bg-surface-container-lowest text-primary"
              loading={pendingReason === f.reason}
              onClick={() => {
                focus.request(f.reason)
                onAcknowledge(f.reason)
              }}
            >
              Acknowledge
            </Button>
          ) : null}
        </div>
      ))}
      {error ? (
        <p role="alert" className="text-body-sm text-error">
          {error}
        </p>
      ) : null}
    </section>
  )
}
