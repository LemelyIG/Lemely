/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useRef, type KeyboardEvent } from "react"
import type { DatasetSummary, SummaryId } from "@/lib/adminReference"
import { cn } from "@/lib/utils"
import { coverageText, PANEL_ID, tabId } from "./referenceModel"


function Meta({ value, one, many, className }: { value: number; one: string; many: string; className?: string }) {
  return (
    <span className="whitespace-nowrap">
      <b className={cn("font-mono font-bold tabular-nums", className ?? "text-on-surface")}>{value.toLocaleString("en-GB")}</b> {value === 1 ? one : many}
    </span>
  )
}

function Figures({ dataset }: { dataset: DatasetSummary }) {
  const { coveragePct, gaps, pendingDrafts } = dataset
  return (
    <>
      {coveragePct === null ? null : (
        <span aria-hidden className="flex h-1.5 gap-1">
          <span className="rounded-pill bg-primary" style={{ flexGrow: Math.max(0, Math.min(100, coveragePct)) }} />
          <span className={cn("rounded-pill", gaps ? "bg-error" : "bg-outline-variant")} style={{ flexGrow: Math.max(0, 100 - coveragePct) }} />
        </span>
      )}
      <span className="flex flex-wrap gap-x-2.5 text-dense-sm font-normal text-on-surface-variant">
        {coveragePct === null ? null : (
          <span className="whitespace-nowrap">
            <b className="font-mono font-bold tabular-nums text-on-surface">{coverageText(coveragePct)}</b> covered
          </span>
        )}
        {gaps ? <Meta value={gaps} one="gap" many="gaps" className="text-error" /> : null}
        {pendingDrafts ? <Meta value={pendingDrafts} one="draft" many="drafts" /> : null}
      </span>
    </>
  )
}

export function DatasetTabs({
  datasets,
  selected,
  onSelect,
}: {
  datasets: readonly DatasetSummary[]
  selected: SummaryId
  onSelect: (id: SummaryId) => void
}) {
  const list = useRef<HTMLDivElement>(null)
  const onKeyDown = (event: KeyboardEvent) => {
    // From the focused tab, not `selected`: the address updates a render later,
    // so a second quick arrow would otherwise move from the old tab.
    const tabs = [...(list.current?.querySelectorAll<HTMLElement>('[role="tab"]') ?? [])]
    const focused = tabs.indexOf(event.target as HTMLElement)
    const at = focused === -1 ? datasets.findIndex(({ id }) => id === selected) : focused
    const last = datasets.length - 1
    const next = { ArrowRight: at === last ? 0 : at + 1, ArrowLeft: at <= 0 ? last : at - 1, Home: 0, End: last }[event.key]
    if (next === undefined) return
    event.preventDefault()
    onSelect(datasets[next].id)
    tabs[next]?.focus()
  }
  return (
    <div
      ref={list}
      role="tablist"
      aria-label="Datasets"
      onKeyDown={onKeyDown}
      className="lm-ref-track grid grid-cols-2 gap-1 rounded-card p-[5px] sidebar:grid-cols-3 shell-lg:grid-cols-6"
    >
      {datasets.map((dataset) => {
        const on = dataset.id === selected
        const none = !dataset.available
        return (
          <button
            key={dataset.id}
            id={tabId(dataset.id)}
            type="button"
            role="tab"
            aria-selected={on}
            aria-controls={PANEL_ID}
            tabIndex={on ? 0 : -1}
            onClick={() => onSelect(dataset.id)}
            className={cn(
              "lm-ref-thumb flex min-w-0 transition-colors flex-col gap-2 rounded-[19px] px-3.5 pb-[13px] pt-3 text-start focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              on ? "text-on-surface" : "text-on-surface-variant hover:text-on-surface",
            )}
          >
            <span className="text-dense-lg font-bold">{dataset.label}</span>
            <span
              className={cn(
                "font-mono text-[22px] font-extrabold leading-none tabular-nums",
                none ? "text-on-surface-variant" : dataset.count === 0 ? "text-error" : "text-on-surface",
              )}
            >
              {none || dataset.count === null ? "–" : dataset.count.toLocaleString("en-GB")}
            </span>
            {none ? <span className="text-dense-sm font-normal text-on-surface-variant">Not loaded yet</span> : <Figures dataset={dataset} />}
          </button>
        )
      })}
    </div>
  )
}
