/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import type { DatasetId } from "@/lib/adminReference"
import type { DiffCategory, ReleasePreview } from "@/lib/adminRelease"
import { DATASET_LABEL, isDataset, PAGE_SIZE } from "../reference/referenceModel"
import { Pager } from "../reference/Pager"
import { DiffLine } from "./DiffPreview"
import { driftTick, readTransferRows, releaseErrorText, releaseKeys, removalsTick, type Ticks } from "./releaseModel"

/** Every row of one dataset and category, a page at a time. */
function AllRows({ transferId, dataset, category, total, hash }: { hash: string; transferId: string; dataset: DatasetId; category: DiffCategory; total: number }) {
  const [page, setPage] = useState(1)
  const client = useQueryClient()
  const result = useQuery({
    queryKey: releaseKeys.rows(transferId, dataset, category, page, hash),
    queryFn: ({ signal }) => readTransferRows(client, transferId, { dataset, category, page, pageSize: PAGE_SIZE, listSha256: hash }, { signal }),
    placeholderData: keepPreviousData,
    retry: false,
  })
  return (
    <QueryState query={result} skeleton={<ListSkeleton rows={3} />} error={{ heading: "We couldn't load these rows", body: releaseErrorText }}>
      {(data) => (
        <>
          <ul className="m-0 list-none p-0">
            {data.rows.map((row) => (
              <DiffLine key={row.keyId} row={row} />
            ))}
          </ul>
          {total > PAGE_SIZE ? <Pager page={page} total={data.total} noun="rows" onPage={setPage} /> : null}
        </>
      )}
    </QueryState>
  )
}

function RowGroup({ preview, transferId, dataset, category, total, hash }: { hash: string; preview: Pick<ReleasePreview, "samples">; transferId: string; dataset: DatasetId; category: DiffCategory; total: number }) {
  const [all, setAll] = useState(false)
  const samples = preview.samples.filter((row) => row.dataset === dataset && row.category === category)
  return (
    <div className="lm-rel-diff">
      <h4 className="m-0 text-dense-lg font-bold text-on-surface">
        {DATASET_LABEL[dataset]} <span className="font-mono text-dense-sm font-normal tabular-nums text-on-surface-variant">· {total.toLocaleString("en-GB")}</span>
      </h4>
      <div className="mt-2">
        {all ? (
          <AllRows hash={hash} transferId={transferId} dataset={dataset} category={category} total={total} />
        ) : (
          <ul className="m-0 list-none p-0">
            {samples.map((row) => (
              <DiffLine key={row.keyId} row={row} />
            ))}
          </ul>
        )}
      </div>
      {!all && total > samples.length ? (
        <Button variant="ghost" size="sm" className="mt-1 pointer-coarse:min-h-11" onClick={() => setAll(true)}>
          Show all {total.toLocaleString("en-GB")}
        </Button>
      ) : null}
    </div>
  )
}

interface ListProps {
  preview: ReleasePreview
  transferId: string
  category: DiffCategory
  hash: string
  ticked: boolean
  title: string
  body: string
  tickLabel: (count: number) => string
  onTick: (hash: string | null) => void
}

function ReviewList({ preview, transferId, category, hash, ticked, title, body, tickLabel, onTick }: ListProps) {
  const groups = Object.entries(preview.counts).flatMap(([id, counts]) => (isDataset(id) && (counts?.[category] ?? 0) > 0 ? [{ dataset: id, total: counts?.[category] ?? 0 }] : []))
  const total = groups.reduce((sum, group) => sum + group.total, 0)
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <h3 className="m-0 text-dense-lg font-bold text-on-surface">{title}</h3>
      <p className="m-0 max-w-prose text-body-sm text-on-surface-variant">{body}</p>
      {groups.map(({ dataset, total: count }) => (
        <RowGroup key={`${dataset}:${hash}`} hash={hash} preview={preview} transferId={transferId} dataset={dataset} category={category} total={count} />
      ))}
      <Checkbox key={hash} label={tickLabel(total)} checked={ticked} onChange={(event) => onTick(event.currentTarget.checked ? hash : null)} />
    </section>
  )
}

/** Rows changed only in production, and rows the release removes: each list accepted with one tick, bound to its hash. */
export function DriftReview({ preview, transferId, ticks, onTick }: { preview: ReleasePreview; transferId: string; ticks: Ticks; onTick: (list: keyof Ticks, hash: string | null) => void }) {
  if (preview.driftSha256 === null && preview.removalsSha256 === null) return null
  return (
    <div className="flex flex-col gap-5">
      {preview.driftSha256 !== null ? (
        <ReviewList
          preview={preview}
          transferId={transferId}
          category="drift"
          hash={preview.driftSha256}
          ticked={ticks.drift === preview.driftSha256}
          title="Changed only in production"
          body="These rows were changed in production after the last release. Select the checkbox to replace them with staging’s version when you release."
          tickLabel={driftTick}
          onTick={(hash) => onTick("drift", hash)}
        />
      ) : null}
      {preview.removalsSha256 !== null ? (
        <ReviewList
          preview={preview}
          transferId={transferId}
          category="removed"
          hash={preview.removalsSha256}
          ticked={ticks.removals === preview.removalsSha256}
          title="Removed from production"
          body="These rows are no longer in staging. Select the checkbox to remove them from production when you release."
          tickLabel={removalsTick}
          onTick={(hash) => onTick("removals", hash)}
        />
      ) : null}
    </div>
  )
}
