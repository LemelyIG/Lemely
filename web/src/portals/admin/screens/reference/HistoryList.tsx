/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import type { Changeset } from "@/lib/adminReference"
import { ChangesetSheet } from "./ChangesetSheet"
import { changesetTitle, changesetWhen, DATASET_LABEL, isDataset } from "./referenceModel"

function counts({ added, changed, removed }: { added: number; changed: number; removed: number }): string {
  return [added && `${added} added`, changed && `${changed} changed`, removed && `${removed} removed`].filter(Boolean).join(", ") || "No changes"
}

export function HistoryList({ changesets, writable }: { changesets: readonly Changeset[]; writable: boolean }) {
  const [open, setOpen] = useState<Changeset | null>(null)
  return (
    <>
      <ul className="m-0 list-none border-y border-outline-variant p-0">
        {changesets.map((changeset) => (
          <li key={changeset.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-outline-variant px-4 py-3.5 last:border-b-0">
            <div className="min-w-0 flex-1 basis-72">
              <p className="m-0 flex flex-wrap items-center gap-2">
                <span className="font-mono text-[12px] tabular-nums text-on-surface-variant">#{changeset.position}</span>
                <span className="text-dense-lg font-bold text-on-surface">{changesetTitle(changeset)}</span>
                {changeset.rolledBackBy ? <Chip tone="neutral">Later reversed</Chip> : null}
              </p>
              <p className="m-0 mt-1 text-dense-sm text-on-surface-variant">{changesetWhen(changeset)}</p>
              {changeset.reason ? <p className="m-0 mt-1 max-w-prose break-words text-dense text-on-surface">{changeset.reason}</p> : null}
            </div>
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0 text-dense-sm text-on-surface-variant">
              {Object.entries(changeset.summary).map(([dataset, summary]) => (
                <li key={dataset}>
                  <span className="font-semibold text-on-surface">{isDataset(dataset) ? DATASET_LABEL[dataset] : "Other"}</span> <span className="tabular-nums">{counts(summary)}</span>
                </li>
              ))}
            </ul>
            <Button variant="secondary" size="sm" aria-label={`View changes in #${changeset.position}`} className="pointer-coarse:min-h-11" onClick={() => setOpen(changeset)}>
              View changes
            </Button>
          </li>
        ))}
      </ul>
      <ChangesetSheet changeset={open} writable={writable} onClose={() => setOpen(null)} />
    </>
  )
}
