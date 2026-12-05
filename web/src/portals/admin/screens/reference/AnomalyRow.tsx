/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { lazy, Suspense, useState } from "react"
import { ArrowSquareOut, Wrench } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import type { AdminEnv } from "@/lib/adminEnv"
import type { AnomalyAck, Finding } from "@/lib/adminReference"
import { findingCopy, SEVERITY_LABEL, sourceLink, whereText } from "./anomalyModel"
import { DATASET_LABEL } from "./referenceModel"

// The one write here, loaded only where marking is allowed.
const ExpectForm = lazy(() => import("./ExpectForm").then((m) => ({ default: m.ExpectForm })))
const UndoExpected = lazy(() => import("./ExpectForm").then((m) => ({ default: m.UndoExpected })))

const TONE = { high: "err", medium: "warn", low: "neutral" } as const

export interface AnomalyRowProps {
  finding: Finding & { ack: AnomalyAck | null }
  /** Fix opens the row in the editor; absent when there is nothing to edit here. */
  onFix?: () => void
  /** Where marking it expected writes, and how the list is read again; absent outside a writable staging. */
  expect?: { env: AdminEnv; onChanged: () => void }
}

/** One finding: its severity in words, what is wrong, where, and what a person can do about it. */
export function AnomalyRow({ finding, onFix, expect }: AnomalyRowProps) {
  const { title, body } = findingCopy(finding)
  const source = sourceLink(finding.sourceUrl)
  const [asking, setAsking] = useState(false)

  return (
    <li className="flex flex-col gap-3 border-t border-outline-variant px-4 py-4 first:border-t-0 shell-lg:flex-row shell-lg:items-start">
      <div className="flex-none shell-lg:w-20">
        <Chip tone={TONE[finding.severity]}>{SEVERITY_LABEL[finding.severity]}</Chip>
      </div>
      <div className="min-w-0 flex-1">
        <h3 className="m-0 text-dense-md font-semibold text-on-surface">{title}</h3>
        <p className="m-0 mt-1 max-w-prose text-body-sm text-on-surface-variant">{body}</p>
        <p className="m-0 mt-1 text-dense-sm text-on-surface-variant">
          {DATASET_LABEL[finding.dataset]} · <span className="font-mono">{whereText(finding)}</span>
        </p>
        {finding.ack ? (
          <p className="m-0 mt-1 text-dense-sm text-on-surface-variant">
            Marked expected{finding.ack.ackedByName ? ` by ${finding.ack.ackedByName}` : ""}: {finding.ack.reason}
          </p>
        ) : null}
        {asking && expect ? (
          <Suspense fallback={null}>
            <ExpectForm env={expect.env} finding={finding} onChanged={expect.onChanged} onDone={() => setAsking(false)} />
          </Suspense>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2 shell-lg:justify-end">
        {onFix ? (
          <Button variant="secondary" size="sm" icon={<Wrench size={16} weight="bold" aria-hidden />} onClick={onFix}>
            Fix
          </Button>
        ) : null}
        {expect && !finding.ack && !asking ? (
          <Button variant="ghost" size="sm" onClick={() => setAsking(true)}>
            Mark expected
          </Button>
        ) : null}
        {expect && finding.ack ? (
          <Suspense
            fallback={
              <Button variant="ghost" size="sm" disabled>
                Undo
              </Button>
            }
          >
            <UndoExpected env={expect.env} ackId={finding.ack.id} onChanged={expect.onChanged} />
          </Suspense>
        ) : null}
        {source ? (
          <a
            href={source}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex min-h-9 items-center gap-1.5 rounded-chip px-3 text-dense-sm font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary pointer-coarse:min-h-11"
          >
            View source
            <ArrowSquareOut size={14} aria-hidden />
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
        ) : null}
      </div>
    </li>
  )
}
