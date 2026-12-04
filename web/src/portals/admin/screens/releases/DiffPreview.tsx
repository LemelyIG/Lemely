/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { DiffCategory, DiffRow, ReleasePreview } from "@/lib/adminRelease"
import { DATASET_LABEL, isDataset, keyLabel } from "../reference/referenceModel"
import "./releases.css"

const SIGN: Partial<Record<DiffCategory, string>> = { added: "+", changed: "~", removed: "−", drift: "~", adopted: "=", kept: "·" }

const WORD: Partial<Record<DiffCategory, string>> = { added: "Added", changed: "Changed", removed: "Removed", drift: "Changed only in production", adopted: "Already the same", kept: "Kept" }

export function DiffLine({ row }: { row: Pick<DiffRow, "category" | "key" | "note"> }) {
  return (
    <li className="lm-rel-line">
      <span aria-hidden className="w-3 flex-none text-on-surface-variant">
        {SIGN[row.category] ?? "·"}
      </span>
      <span className="sr-only">{WORD[row.category] ?? row.category}: </span>
      <span className="text-on-surface">{keyLabel(row.key)}</span>
      {row.note ? (
        <span className="text-on-surface-variant">
          <span aria-hidden>· </span>
          {row.note}
        </span>
      ) : null}
    </li>
  )
}

const SHOWN: DiffCategory[] = ["added", "changed", "removed"]

/** What the release changes, per dataset: counts, then the first rows of each. */
export function DiffPreview({ preview }: { preview: Pick<ReleasePreview, "counts" | "samples"> }) {
  const datasets = Object.entries(preview.counts)
  return (
    <div className="flex flex-col gap-3">
      {datasets.map(([id, counts = {}]) => {
        if (!isDataset(id)) return null
        const dataset = id
        const added = counts.added ?? 0
        const changed = counts.changed ?? 0
        const removed = counts.removed ?? 0
        const samples = preview.samples.filter((row) => row.dataset === dataset && SHOWN.includes(row.category))
        const more = added + changed + removed - samples.length
        return (
          <section key={dataset} aria-label={DATASET_LABEL[dataset]} className="lm-rel-diff">
            <h4 className="m-0 text-dense-lg font-bold text-on-surface">{DATASET_LABEL[dataset]}</h4>
            <p className="m-0 mt-0.5 text-dense-sm tabular-nums text-on-surface-variant">
              {added.toLocaleString("en-GB")} added · {changed.toLocaleString("en-GB")} changed · {removed.toLocaleString("en-GB")} removed
            </p>
            {samples.length > 0 ? (
              <ul className="m-0 mt-2 list-none p-0">
                {samples.map((row) => (
                  <DiffLine key={`${row.category} ${row.keyId}`} row={row} />
                ))}
                {more > 0 ? <li className="lm-rel-line text-on-surface-variant">and {more.toLocaleString("en-GB")} more {more === 1 ? "row" : "rows"}</li> : null}
              </ul>
            ) : null}
          </section>
        )
      })}
    </div>
  )
}
