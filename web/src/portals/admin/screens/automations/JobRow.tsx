/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretRight } from "@phosphor-icons/react"
import { Link } from "react-router-dom"
import { Chip } from "@/components/ui/chip"
import { Switch } from "@/components/ui/switch"
import type { Job } from "@/lib/adminAutomations"
import { cn } from "@/lib/utils"
import { ArmButton } from "../reference/ArmButton"
import { agoText, isOpen, jobCopy, reviewLink, runStatus, scheduleText } from "./automationModel"
import { RunLog } from "./RunLog"

// The fixed columns, gaps, and padding use about 39rem. Keep room for the job name.
export const JOB_GRID = "@3xl/jobs:grid @3xl/jobs:grid-cols-[2.5rem_minmax(0,1fr)_7rem_12rem_5.5rem_8.5rem] @3xl/jobs:items-center"

interface JobRowProps {
  job: Job
  /** Why the controls are off, or null when this admin may use them. */
  why: string | null
  busy: boolean
  expanded: boolean
  onExpand: () => void
  onSetEnabled: (job: Job, enabled: boolean) => void
  onRunNow: (job: Job) => void
}

/** One automation: what it does, when, how its last run went, its on switch and Run now. */
export function JobRow({ job, why, busy, expanded, onExpand, onSetEnabled, onRunNow }: JobRowProps) {
  const { description, effect } = jobCopy(job.id)
  const status = runStatus(job.lastRun)
  const ago = agoText(job.lastRun?.finishedAt ?? job.lastRun?.createdAt ?? null)
  const review = reviewLink(job.lastRun)
  const running = isOpen(job.lastRun)
  const logId = `run-log-${job.id}`
  return (
    <li className="border-t border-outline-variant first:border-t-0">
      <div className={cn("grid grid-cols-[2.5rem_minmax(0,1fr)] gap-x-2 gap-y-2 px-2 py-3", JOB_GRID)}>
        <button
          type="button"
          className="row-span-4 grid size-10 place-items-center self-start rounded-md text-on-surface-variant transition-colors hover:bg-surface-container-high focus-visible:outline-2 focus-visible:outline-primary @3xl/jobs:row-span-1 @3xl/jobs:self-center"
          aria-expanded={expanded}
          aria-controls={expanded && job.lastRun ? logId : undefined}
          disabled={job.lastRun === null}
          aria-label={job.lastRun === null ? `${job.label}: no runs yet` : `${expanded ? "Hide" : "Show"} the last run of ${job.label}`}
          onClick={onExpand}
        >
          <CaretRight size={16} aria-hidden className={cn("transition-transform motion-reduce:transition-none", expanded && "rotate-90 rtl:-rotate-90", job.lastRun === null && "opacity-40")} />
        </button>
        <div className="min-w-0">
          <h3 className="m-0 text-dense-md font-semibold text-on-surface">{job.label}</h3>
          <p className="m-0 text-dense-sm text-on-surface-variant">{description}</p>
          <p className="m-0 text-dense-sm font-medium text-on-surface">{effect}</p>
        </div>
        <p className="m-0 text-dense-sm text-on-surface">
          <span className="text-on-surface-variant @3xl/jobs:sr-only">Schedule: </span>
          {scheduleText(job.intervalMinutes)}
        </p>
        <div className="flex min-w-0 flex-col gap-1">
          <span className="flex flex-wrap items-center gap-2">
            <Chip tone={status.tone}>{status.word}</Chip>
            {ago ? <span className="text-dense-sm text-on-surface-variant">{ago}</span> : null}
          </span>
          {status.detail ? <span className="text-dense-sm text-on-surface-variant">{status.detail}</span> : null}
          {job.failures > 1 ? <span className="text-dense-sm text-error">Failed {job.failures} times in a row</span> : null}
          {review ? (
            <Link className="text-dense-sm font-semibold text-primary underline underline-offset-2" to={review.to}>
              {review.text}
            </Link>
          ) : null}
        </div>
        <div className="col-start-2 flex flex-wrap items-center gap-3 @3xl/jobs:contents">
          <Switch
            label={job.enabled ? "On" : "Off"}
            aria-label={`Run ${job.label} on its schedule`}
            checked={job.enabled}
            disabled={why !== null || busy}
            title={why ?? undefined}
            onCheckedChange={(enabled) => onSetEnabled(job, enabled)}
          />
          <ArmButton
            variant="secondary"
            size="sm"
            label={running ? "Running" : "Run now"}
            armedLabel="Click again to run"
            armKey={`${job.id} ${job.lastRun?.id ?? ""}`}
            disabled={why !== null || busy || running}
            title={why ?? undefined}
            onConfirm={() => onRunNow(job)}
          />
        </div>
      </div>
      {expanded && job.lastRun ? <RunLog runId={job.lastRun.id} id={logId} /> : null}
    </li>
  )
}
