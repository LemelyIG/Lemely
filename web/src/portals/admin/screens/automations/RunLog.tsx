/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CheckCircle, WarningCircle, XCircle } from "@phosphor-icons/react"
import { useQuery } from "@tanstack/react-query"
import { Link } from "react-router-dom"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { getRun, type LogLine } from "@/lib/adminAutomations"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import { automationKeys, durationText, logCounts, pageVisible, reviewLink, runPollEvery } from "./automationModel"

const LEVEL = {
  ok: { Icon: CheckCircle, word: "Done", className: "text-success-text" },
  warning: { Icon: WarningCircle, word: "Warning", className: "text-on-tertiary-container" },
  error: { Icon: XCircle, word: "Error", className: "text-error" },
} as const

function Step({ line }: { line: LogLine }) {
  const { Icon, word, className } = LEVEL[line.level]
  return (
    <li className="grid grid-cols-[auto_1fr_auto] items-start gap-3 px-4 py-2">
      <Icon size={16} weight="fill" className={`mt-0.5 ${className}`} aria-hidden />
      {/* Log text is shown as text, never as markup. */}
      <p className="m-0 min-w-0 break-words text-dense-sm text-on-surface">
        <span className="sr-only">{word}: </span>
        {line.message}
      </p>
      <span className="font-mono text-dense-sm tabular-nums text-on-surface-variant">{durationText(line.ms)}</span>
    </li>
  )
}

/** One run's report: every step, warnings and errors called out, drafts linked for review. */
export function RunLog({ runId, id }: { runId: string; id: string }) {
  const result = useQuery({
    queryKey: automationKeys.run(runId),
    queryFn: ({ signal }) => getRun(runId, signal),
    refetchInterval: (query) => runPollEvery(query.state.data, pageVisible()),
  })
  return (
    <div id={id} className="border-t border-outline-variant bg-surface-container-low">
      <QueryState
        query={result}
        skeleton={<ListSkeleton rows={3} />}
        error={{ heading: "We couldn't load this run's report", body: adminLoadFailureMessage, compact: true }}
      >
        {(run) => {
          const counts = logCounts(run.steps)
          const review = reviewLink(run)
          return (
            <>
              <p className="m-0 flex flex-wrap gap-x-4 gap-y-1 px-4 pt-3 text-dense-sm text-on-surface-variant">
                <span>{counts.text}</span>
                {run.draftCount > 0 ? <span>{run.draftCount === 1 ? "1 draft waiting in staging" : `${run.draftCount.toLocaleString("en-GB")} drafts waiting in staging`}</span> : null}
                {review ? (
                  <Link className="font-semibold text-primary underline underline-offset-2" to={review.to}>
                    {review.text}
                  </Link>
                ) : null}
              </p>
              {run.steps.length === 0 ? (
                <p className="m-0 px-4 py-3 text-dense-sm text-on-surface-variant">No steps recorded yet.</p>
              ) : (
                <ol aria-label="Run report" className="m-0 list-none p-0 py-1">
                  {run.steps.map((line, index) => (
                    <Step key={`${index} ${line.at}`} line={line} />
                  ))}
                </ol>
              )}
            </>
          )
        }}
      </QueryState>
    </div>
  )
}
