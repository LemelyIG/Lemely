/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { ForwardArrow } from "@/components/ui/inline-arrow"
import { lazy, Suspense, useState } from "react"
import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { Chip } from "@/components/ui/chip"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { EmptyState } from "@/components/ui/state-views"
import { getChangeset, type ChangeRow, type Changeset } from "@/lib/adminReference"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import { Pager } from "./Pager"
import { SheetFrame } from "./SheetFrame"
import { changedFields, type FieldChange, changesetTitle, changesetWhen, DATASET_LABEL, isDataset, keyLabel, referenceKeys } from "./referenceModel"

/** One row's changed fields, before then after. */
export function ChangeFields({ fields }: { fields: readonly FieldChange[] }) {
  if (fields.length === 0) return null
  return (
    <dl className="m-0 mt-2.5 flex flex-col gap-2">
      {fields.map(({ field, before, after }) => (
        <div key={field} className="grid gap-x-3 gap-y-0.5 shell-sm:grid-cols-[10rem_1fr]">
          <dt className="text-dense-sm text-on-surface-variant first-letter:uppercase">{field}</dt>
          <dd className="m-0 break-words font-mono text-[12px] tabular-nums text-on-surface">
            {before === null ? null : (
              <del className="text-on-surface-variant">
                <span className="sr-only">Before: </span>
                {before}
              </del>
            )}
            {before !== null && after !== null ? <span aria-hidden className="mx-1.5 inline-flex align-middle text-on-surface-variant"><ForwardArrow size={12} /></span> : null}
            {after === null ? null : (
              <ins className="no-underline">
                <span className="sr-only">After: </span>
                {after}
              </ins>
            )}
          </dd>
        </div>
      ))}
    </dl>
  )
}

export function ChangeList({ rows }: { rows: readonly ChangeRow[] }) {
  return (
    <ul className="m-0 flex list-none flex-col gap-3 p-0">
      {rows.map((change) => {
        const kind = change.before === null ? "Added" : change.after === null ? "Removed" : "Changed"
        const fields = changedFields(change)
        return (
          <li key={`${change.dataset} ${JSON.stringify(change.key)}`} className="rounded-inner bg-surface-container p-3.5">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="m-0 font-mono text-dense-lg font-bold tabular-nums text-on-surface">{keyLabel(change.key)}</h3>
              <Chip tone={kind === "Added" ? "ok" : kind === "Removed" ? "err" : "info"}>{kind}</Chip>
              <span className="ms-auto text-dense-sm text-on-surface-variant">{isDataset(change.dataset) ? DATASET_LABEL[change.dataset] : null}</span>
            </div>
            <ChangeFields fields={fields} />
          </li>
        )
      })}
    </ul>
  )
}

function Changes({ id }: { id: string }) {
  const [page, setPage] = useState(1)
  const query = useQuery({
    queryKey: referenceKeys.changeset(id, page),
    queryFn: ({ signal }) => getChangeset(id, page, { signal }),
    placeholderData: keepPreviousData,
  })
  return (
    <QueryState
      query={query}
      skeleton={<ListSkeleton rows={4} />}
      error={{ heading: "We couldn't load these changes", body: adminLoadFailureMessage }}
      isEmpty={(data) => data.rows.length === 0}
      empty={<EmptyState compact heading="No row changes to show" />}
    >
      {(data) => (
        <div aria-busy={query.isPlaceholderData || undefined}>
          <ChangeList rows={data.rows} />
          <Pager page={page} total={data.total} noun="changes" onPage={setPage} />
        </div>
      )}
    </QueryState>
  )
}

const RollbackPanel = lazy(() => import("./RollbackPanel").then((m) => ({ default: m.RollbackPanel })))

/** One changeset, row by row. A writable staging may roll a release back. */
export function ChangesetSheet({ changeset, writable, onClose }: { changeset: Changeset | null; writable: boolean; onClose: () => void }) {
  const canRollBack = writable && changeset !== null && changeset.kind === "publish" && changeset.rolledBackBy === null
  return (
    <SheetFrame
      open={changeset !== null}
      onClose={onClose}
      closeLabel="Close changes"
      note={changeset ? `#${changeset.position}` : null}
      title={changeset ? changesetTitle(changeset) : ""}
      description={changeset ? `${changesetWhen(changeset)}${changeset.reason ? `. ${changeset.reason}` : ""}` : ""}
      footer={
        canRollBack ? (
          <Suspense fallback={null}>
            <RollbackPanel key={changeset.id} changeset={changeset} onDone={onClose} />
          </Suspense>
        ) : undefined
      }
    >
      {changeset ? <Changes key={changeset.id} id={changeset.id} /> : null}
    </SheetFrame>
  )
}
