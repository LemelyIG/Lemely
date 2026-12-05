/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { ArrowCounterClockwise, ArrowClockwise } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import type { AdminEnv } from "@/lib/adminEnv"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import { keptCount, listReleaseChangesets, releaseLabel, type ReleaseChangeset, type ReleaseStatus } from "@/lib/adminRelease"
import { changesetWhen, DATASET_LABEL, isDataset } from "../reference/referenceModel"
import { Pager } from "../reference/Pager"
import { historyAction, releaseKeys, statusText, type HistoryAction } from "./releaseModel"
import "./releases.css"

const TONE: Record<NonNullable<ReleaseStatus>, "ok" | "info" | "neutral"> = { live: "ok", rolled_back: "info", superseded: "neutral" }

function title(changeset: ReleaseChangeset): string {
  const names = changeset.datasets.filter(isDataset).map((id) => DATASET_LABEL[id])
  const what = names.length > 0 ? names.join(", ") : "No datasets"
  return changeset.kind === "rollback" ? `Rollback · ${what}` : what
}

interface HistoryProps {
  env: AdminEnv
  /** A confirmation is out: Roll back and Restore wait, so it can't be replaced mid-countdown. */
  locked?: boolean
  onAction: (action: HistoryAction) => void
}

function HistoryRow({ changeset, env, locked, onAction }: HistoryProps & { changeset: ReleaseChangeset }) {
  const action = historyAction(changeset, env)
  const status = statusText(changeset.status)
  const kept = keptCount(changeset)
  const id = changeset.releaseNo !== null ? releaseLabel(changeset.releaseNo) : `#${changeset.position}`
  const note = [changesetWhen(changeset), changeset.createdBy ? `by ${changeset.createdBy}` : null, changeset.reason || null, kept > 0 ? `${kept.toLocaleString("en-GB")} teacher ${kept === 1 ? "row" : "rows"} kept` : null]
    .filter(Boolean)
    .join(" · ")
  return (
    <li className="lm-rel-row">
      <span className="font-mono text-dense-lg font-bold tabular-nums text-on-surface">{id}</span>
      <div className="min-w-0">
        <p className="m-0 truncate text-dense-lg font-semibold text-on-surface">{title(changeset)}</p>
        <p className="m-0 mt-0.5 text-dense-sm text-on-surface-variant">{note}</p>
      </div>
      <span>{status && changeset.status ? <Chip tone={TONE[changeset.status]}>{status}</Chip> : null}</span>
      <span>
        {action ? (
          <Button
            variant={action.op === "rollback" ? "secondary" : "ghost"}
            size="sm"
            className="pointer-coarse:min-h-11"
            icon={action.op === "rollback" ? <ArrowCounterClockwise size={15} weight="bold" aria-hidden /> : <ArrowClockwise size={15} weight="bold" aria-hidden />}
            aria-label={`${action.op === "rollback" ? "Roll back" : "Restore"} ${action.label}`}
            disabled={locked}
            onClick={() => onAction(action)}
          >
            {action.op === "rollback" ? "Roll back" : "Restore"}
          </Button>
        ) : null}
      </span>
    </li>
  )
}

/** Production's releases and rollbacks, newest first. Roll back and Restore need production active (R17). */
export function ReleaseHistory({ env, locked = false, onAction }: HistoryProps) {
  const [page, setPage] = useState(1)
  const result = useQuery({
    queryKey: releaseKeys.history("production", page),
    queryFn: ({ signal }) => listReleaseChangesets(page, "production", { signal }),
    placeholderData: keepPreviousData,
  })
  return (
    <section aria-labelledby="release-history" className="lm-rel-panel rounded-card">
      <header className="flex flex-wrap items-baseline justify-between gap-2 px-4 pb-2 pt-4">
        <h2 id="release-history" className="m-0 text-dense-lg font-bold text-on-surface">
          Release history
        </h2>
        <p className="m-0 text-dense-sm text-on-surface-variant">Production snapshots · newest first</p>
      </header>
      <QueryState
        query={result}
        skeleton={<ListSkeleton rows={4} />}
        error={{ heading: "We couldn't load the release history", body: adminLoadFailureMessage }}
        isEmpty={(data) => data.rows.length === 0}
        empty={<p className="m-0 px-4 pb-4 text-body-sm text-on-surface-variant">No releases yet. The first one you release shows here.</p>}
      >
        {(data) => (
          <>
            <ul className="m-0 list-none border-t border-outline-variant p-0">
              {data.rows.map((changeset) => (
                <HistoryRow key={changeset.id} changeset={changeset} env={env} locked={locked} onAction={onAction} />
              ))}
            </ul>
            {data.total > data.rows.length ? <Pager page={page} total={data.total} noun="changes" onPage={setPage} /> : null}
          </>
        )}
      </QueryState>
    </section>
  )
}
