/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { useSearchParams } from "react-router-dom"
import { ClockCounterClockwise, GridFour, LockSimple, MagnifyingGlass, Rows, UploadSimple, WarningDiamond, type Icon } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { Input } from "@/components/ui/input"
import { Kbd } from "@/components/ui/kbd"
import { CardGridSkeleton, ListSkeleton } from "@/components/ui/loading-shapes"
import { EmptyState, ErrorState } from "@/components/ui/state-views"
import { activeEnv, type AdminEnv } from "@/lib/adminEnv"
import type { ReleaseSummary } from "@/lib/adminRelease"
import { ReleaseStrip } from "./ReleaseStrip"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import {
  getReferenceCoverage,
  getReferenceSummary,
  listChangesets,
  listReferenceRows,
  type Coverage,
  type DatasetId,
  type Finding,
  type SaveDraftBody,
  type ReferenceSummary,
  type ReferenceRow,
  type RowQuery,
  type RowSource,
  type RowStatus,
} from "@/lib/adminReference"
import { AnomalyList } from "./AnomalyList"
import { fixSheet } from "./anomalyModel"
import { CoverageGrid } from "./CoverageGrid"
import { Kept } from "./Kept"
import { DatasetTabs } from "./DatasetTabs"
import { ExportMenu } from "./ExportMenu"
import { HistoryList } from "./HistoryList"
import { Pager } from "./Pager"
import { ReferenceFilterMenu } from "./ReferenceFilterMenu"
import { ReferenceSortMenu } from "./ReferenceSortMenu"
import { RowsTable } from "./RowsTable"
import { SavedViewsMenu } from "./SavedViewsMenu"
import {
  canWrite,
  datasetState,
  hasFilters,
  hasCoverage,
  isDataset,
  PANEL_ID,
  tabId,
  parseReferenceState,
  referenceKeys,
  referenceParams,
  reviewOnArrival,
  rowGone,
  rowQuery,
  SOURCE_LABEL,
  STATUS_LABEL,
  type ReferenceState,
  type ReferenceView,
} from "./referenceModel"
import "./reference.css"

// Writing is loaded only where it is allowed: staging, when the server says so.
const RowEditor = lazy(() => import("./RowEditor").then((m) => ({ default: m.RowEditor })))
const ImportDialog = lazy(() => import("./ImportDialog").then((m) => ({ default: m.ImportDialog })))
const UploadPanel = lazy(() => import("./UploadPanel").then((m) => ({ default: m.UploadPanel })))
const ReviewSheet = lazy(() => import("./ReviewSheet").then((m) => ({ default: m.ReviewSheet })))

/*
 * Platform admin: the exam reference data.
 *
 * Filters, sort, page and view live in the URL; only filter sets are ever kept
 * in the browser. Production is read only. In a writable staging, edits,
 * imports and uploads become drafts, published from the review. The whole tree remounts on an environment switch (`AdminRoot`), so
 * no row of one environment outlives a move to the other.
 */

/**
 * `narrow` (filters, search, sort) takes the place of the current entry and keeps
 * the scroll; `move` (a tab, a view, a page) is a step Back can undo.
 */
type ChangeKind = "narrow" | "move"
type Change = (patch: Partial<ReferenceState> | ((latest: ReferenceState) => Partial<ReferenceState>), kind?: ChangeKind) => void

const SEARCH_DELAY = 250

function SearchBox({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const [text, setText] = useState(value)
  const input = useRef<HTMLInputElement>(null)
  const committed = useRef(value)
  const commit = useRef(onChange)
  useEffect(() => {
    commit.current = onChange
  })
  // Back, Forward and "Clear filters" change the search from outside.
  useEffect(() => {
    if (value === committed.current) return
    committed.current = value
    setText(value)
  }, [value])
  useEffect(() => {
    const next = text.trim()
    if (next === committed.current) return
    const timer = setTimeout(() => {
      committed.current = next
      commit.current(next)
    }, SEARCH_DELAY)
    return () => clearTimeout(timer)
  }, [text])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return
      const target = event.target as HTMLElement
      if (target.closest('input, textarea, [contenteditable="true"], [role="dialog"], [role="menu"]')) return
      event.preventDefault()
      input.current?.focus()
    }
    document.addEventListener("keydown", onKey)
    return () => document.removeEventListener("keydown", onKey)
  }, [])
  return (
    <Input
      ref={input}
      label="Search rows"
      labelClassName="sr-only"
      type="search"
      maxLength={100}
      value={text}
      placeholder="Search rows, e.g. 0580"
      onChange={(event) => setText(event.target.value)}
      leadingIcon={<MagnifyingGlass size={16} aria-hidden />}
      trailingIcon={
        <Kbd aria-hidden className="pointer-coarse:hidden">
          /
        </Kbd>
      }
      // Gives up width before the toolbar gives up its one row.
      wrapperClassName="w-full gap-0 shell-sm:w-[272px] shell-lg:w-auto shell-lg:max-w-[272px] shell-lg:flex-1 shell-lg:basis-40"
      className="lm-ref-field min-h-9 rounded-chip border-transparent bg-surface-container py-1.5 pointer-coarse:min-h-11"
    />
  )
}

const VIEW_OPTIONS: readonly { view: ReferenceView; label: string; icon: Icon }[] = [
  { view: "rows", label: "Rows", icon: Rows },
  { view: "coverage", label: "Coverage", icon: GridFour },
  { view: "history", label: "History", icon: ClockCounterClockwise },
  { view: "anomalies", label: "Anomalies", icon: WarningDiamond },
]

function ViewSwitch({ view, coverage, openAnomalies, onChange }: { view: ReferenceView; coverage: boolean; openAnomalies?: number; onChange: (view: ReferenceView) => void }) {
  return (
    <div role="group" aria-label="View" className="lm-ref-track flex rounded-chip p-[3px]">
      {VIEW_OPTIONS.filter((option) => coverage || option.view !== "coverage").map(({ view: value, label, icon: Glyph }) => (
        <button
          key={value}
          type="button"
          aria-pressed={view === value}
          onClick={() => onChange(value)}
          className="lm-ref-thumb inline-flex min-h-7 transition-colors items-center gap-1.5 rounded-[9px] px-3 text-dense-sm font-semibold text-on-surface-variant hover:text-on-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary aria-pressed:text-on-surface pointer-coarse:min-h-11"
        >
          <Glyph size={14} aria-hidden />
          {label}{value === "anomalies" && openAnomalies ? ` ${openAnomalies.toLocaleString("en-GB")}` : null}
        </button>
      ))}
    </div>
  )
}

const labelled = <T extends string>(labels: Record<T, string>) => (Object.entries(labels) as [T, string][]).map(([value, label]) => ({ value, label }))

function Toolbar({ state, dataset, coverage, searchKey, change, search, openAnomalies }: { state: ReferenceState; dataset: DatasetId | null; coverage: Coverage | undefined; searchKey: number; change: Change; search: (q: string) => void; openAnomalies?: number }) {
  // A dataset that isn't loaded offers only the way to another view.
  const rows = state.view === "rows" && dataset !== null
  const listed = dataset !== null && hasCoverage(dataset)
  return (
    <div className="flex flex-wrap items-center gap-2 px-4 py-3.5">
      {rows ? <SearchBox key={searchKey} value={state.q} onChange={search} /> : null}
      {state.view === "history" || state.view === "anomalies" || !listed ? null : (
        <ReferenceFilterMenu
          label="Subject"
          any="All subjects"
          value={state.subject}
          options={(coverage?.subjects ?? []).map(({ code, name }) => ({ value: code, label: code, detail: name }))}
          onChange={(subject) => change({ subject })}
        />
      )}
      {rows ? (
        <>
          {listed ? (
            <ReferenceFilterMenu
              label="Session"
              any="All sessions"
              value={state.session}
              options={(coverage?.sessions ?? []).map((session) => ({ value: session, label: session }))}
              onChange={(session) => change({ session })}
            />
          ) : null}
          <ReferenceFilterMenu<RowStatus> label="Status" any="Any status" value={state.status} options={labelled(STATUS_LABEL)} onChange={(status) => change({ status })} />
          <ReferenceFilterMenu<RowSource> label="Source" any="Any source" value={state.source} options={labelled(SOURCE_LABEL)} onChange={(source) => change({ source })} />
          {dataset ? <ReferenceSortMenu dataset={dataset} sort={state.sort} dir={state.dir} onChange={change} /> : null}
        </>
      ) : null}
      <div className="flex flex-wrap items-center gap-2 shell-lg:ms-auto">
        {rows ? <SavedViewsMenu filters={state} onApply={(filters) => change({ ...filters })} /> : null}
        <ViewSwitch view={state.view} coverage={listed} openAnomalies={openAnomalies} onChange={(view) => change({ view }, "move")} />
      </div>
    </div>
  )
}

function RowsView({ state, dataset, names, change, onEdit }: { state: ReferenceState; dataset: DatasetId; names: Record<string, string>; change: Change; onEdit?: (row: ReferenceRow, rows: RowQuery) => void }) {
  const query = rowQuery(state)
  const result = useQuery({
    queryKey: referenceKeys.rows(dataset, query),
    queryFn: ({ signal }) => listReferenceRows(dataset, query, { signal }),
    // Never another dataset's rows, even for the moment this one's load.
    placeholderData: (previous, from) => (from?.queryKey[3] === dataset ? previous : undefined),
  })
  const narrowed = hasFilters(state) || state.q !== ""
  return (
    <Kept
      query={result}
      skeleton={<div className="px-4 pb-4"><ListSkeleton rows={8} /></div>}
      error={{ heading: "We couldn't load these rows", body: adminLoadFailureMessage }}
    >
      {(page) =>
        page.rows.length > 0 ? (
          <>
            {page.rows.some(rowGone) ? (
              <div role="status" className="flex flex-wrap items-center gap-3 px-4 pb-3 text-body-sm text-on-surface-variant">
                Some rows were removed since this page loaded.
                <Button variant="secondary" size="sm" loading={result.isFetching} onClick={() => void result.refetch()}>
                  Refresh
                </Button>
              </div>
            ) : null}
            <RowsTable
              dataset={dataset}
              rows={page.rows}
              names={names}
              sort={state.sort}
              dir={state.dir}
              stale={result.isPlaceholderData}
              onSort={change}
              onEdit={onEdit && ((row) => onEdit(row, query))}
            />
            <Pager page={state.page} total={page.total} noun="rows" onPage={(next) => change({ page: next }, "move")} />
          </>
        ) : page.total > 0 ? (
          <EmptyState kicker={null} heading="Nothing on this page" body="There are fewer rows than this page number." action={{ label: "First page", onClick: () => change({ page: 1 }, "move") }} />
        ) : narrowed ? (
          <EmptyState
            kicker={null}
            heading="No rows match"
            body="Try fewer filters or a shorter search."
            action={{ label: "Clear filters", onClick: () => change({ subject: null, session: null, status: null, source: null, q: "" }) }}
          />
        ) : (
          <EmptyState kicker={null} heading="No rows yet" body="Nothing has been loaded into this dataset." />
        )
      }
    </Kept>
  )
}

function HistoryView({ page, change, writable }: { page: number; change: Change; writable: boolean }) {
  const result = useQuery({
    queryKey: referenceKeys.changesets(page),
    queryFn: ({ signal }) => listChangesets(page, { signal }),
    placeholderData: keepPreviousData,
  })
  return (
    <Kept
      query={result}
      skeleton={<div className="px-4 pb-4"><ListSkeleton rows={4} /></div>}
      error={{ heading: "We couldn't load the history", body: adminLoadFailureMessage }}
      isEmpty={(data) => data.total === 0}
      empty={<EmptyState kicker={null} heading="No changes yet" body="Changes that reach students are listed here." />}
    >
      {(data) =>
        data.rows.length > 0 ? (
          <>
            <HistoryList changesets={data.rows} writable={writable} />
            <Pager page={page} total={data.total} noun="entries" onPage={(next) => change({ page: next }, "move")} />
          </>
        ) : (
          // Past the last page: the history is there, just not on this page.
          <EmptyState kicker={null} heading="Nothing on this page" body="There are fewer entries than this page number." action={{ label: "First page", onClick: () => change({ page: 1 }, "move") }} />
        )
      }
    </Kept>
  )
}

interface Controls {
  change: Change
  search: (q: string) => void
  /** Changes when a search still being typed must be dropped. */
  searchKey: number
  /** Staging, and the server says so. */
  writable: boolean
  /** Opens a row in the editor; only where writing is allowed. */
  edit?: (row: ReferenceRow, rows: RowQuery) => void
  /** The environment the screen reads. */
  env: AdminEnv | null
  openAnomalies?: number
  /** Opens an anomaly's row in the editor as a fix; only where writing is allowed. */
  fix?: (finding: Finding) => void
  marked: boolean
  onMarked: (marked: boolean) => void
}

function DatasetPanel({ state, dataset, controls }: { state: ReferenceState; dataset: DatasetId; controls: Controls }) {
  const { change } = controls
  const coverage = useQuery({
    queryKey: referenceKeys.coverage(dataset),
    queryFn: ({ signal }) => getReferenceCoverage(dataset, { signal }),
    // The catalogue has none: the server answers 404 dataset_unavailable.
    enabled: hasCoverage(dataset),
  })
  const names = Object.fromEntries((coverage.data?.subjects ?? []).map(({ code, name }) => [code, name]))
  const shown = (data: Coverage) => (state.subject === null ? data.subjects : data.subjects.filter(({ code }) => code === state.subject))
  return (
    <>
      <Toolbar state={state} dataset={dataset} coverage={coverage.data} searchKey={controls.searchKey} change={change} search={controls.search} openAnomalies={controls.openAnomalies} />
      {state.view === "rows" ? (
        <RowsView state={state} dataset={dataset} names={names} change={change} onEdit={controls.edit} />
      ) : state.view === "history" ? (
        <HistoryView page={state.page} change={change} writable={controls.writable} />

      ) : (
        <Kept
          query={coverage}
          skeleton={<div className="px-4 pb-4"><ListSkeleton rows={5} /></div>}
          error={{ heading: "We couldn't load coverage", body: adminLoadFailureMessage }}
          isEmpty={(data) => shown(data).length === 0 || data.sessions.length === 0}
          empty={<EmptyState kicker={null} heading="No coverage to show" body="No subject here has an expected session." />}
        >
          {(data) => <CoverageGrid coverage={{ ...data, subjects: shown(data) }} onOpen={(subject, session) => change({ view: "rows", subject, session, status: null, source: null, q: "" }, "move")} />}
        </Kept>
      )}
    </>
  )
}

function Screen({ summary, state, controls }: { summary: ReferenceSummary; state: ReferenceState; controls: Controls }) {
  const tab = summary.datasets.find(({ id }) => id === state.dataset)
  return (
    <>
      <DatasetTabs datasets={summary.datasets} selected={state.dataset} onSelect={(dataset) => controls.change((latest) => datasetState(latest, dataset), "move")} />
      <section id={PANEL_ID} role="tabpanel" aria-labelledby={tabId(state.dataset)} className="lm-ref-panel min-w-0 rounded-card pb-1">
        {state.view === "anomalies" && controls.env ? (
          <>
            <Toolbar state={state} dataset={isDataset(state.dataset) ? state.dataset : null} coverage={undefined} searchKey={controls.searchKey} change={controls.change} search={controls.search} openAnomalies={controls.openAnomalies} />
            <AnomalyList env={controls.env} writable={controls.writable} page={state.page} onPage={(page) => controls.change({ page }, "move")} onFix={controls.fix} marked={controls.marked} onMarked={controls.onMarked} />
          </>
        ) : tab?.available && isDataset(state.dataset) ? (
          <DatasetPanel state={state} dataset={state.dataset} controls={controls} />
        ) : (
          <>
            <Toolbar state={state} dataset={null} coverage={undefined} searchKey={controls.searchKey} change={controls.change} search={controls.search} openAnomalies={controls.openAnomalies} />
            <EmptyState kicker={null} heading="Not loaded yet" body="Nothing has been loaded into this dataset." />
          </>
        )}
      </section>
    </>
  )
}

function Header({ children }: { children?: ReactNode }) {
  const production = activeEnv() === "production"
  return (
    <header className="flex flex-wrap items-end gap-x-6 gap-y-3">
      <div className="min-w-0 flex-1 basis-80">
        <h1 className="text-display-lg text-on-surface">Reference data</h1>
        <p className="max-w-prose text-body-md text-on-surface-variant">
          {production
            ? "The boundaries, mark schemes, dates and syllabuses students see now."
            : "The boundaries, mark schemes, dates and syllabuses held in staging."}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">{children}</div>
    </header>
  )
}

type Sheet =
  | { kind: "edit"; dataset: DatasetId; row: Pick<ReferenceRow, "key" | "keyId">; rows?: RowQuery; origin?: SaveDraftBody["origin"] }
  | { kind: "import"; dataset: DatasetId }
  | { kind: "upload"; dataset: "corpus_files" }
  | { kind: "review" }

export function ReferenceData() {
  const [params, setParams] = useSearchParams()
  const state = parseReferenceState(params)
  const result = useQuery({
    queryKey: referenceKeys.summary,
    queryFn: ({ signal }) => getReferenceSummary({ signal }),
  })
  const summary = result.data
  const env = activeEnv()
  // The server's own name for itself must be the one on the frame around it.
  const mismatched = summary !== undefined && summary.environment !== env
  const readOnly = env === "production" || summary?.writable === false
  const writable = !mismatched && canWrite(env, summary)
  const [sheet, setSheet] = useState<Sheet | null>(null)
  const [marked, setMarked] = useState(false)
  // A sheet for one dataset closes when the address moves to another. Leaving
  // with unsaved work waits on the sheet's own confirm before the address moves.
  const open = sheet?.kind === "edit" && sheet.origin === "anomaly_fix"
    ? state.view === "anomalies" ? sheet : null
    : sheet !== null && "dataset" in sheet && sheet.dataset !== state.dataset ? null : sheet
  useEffect(() => {
    if (open === null && sheet !== null) setSheet(null)
  }, [open, sheet])
  useEffect(() => {
    const next = reviewOnArrival(params, writable)
    if (next === null) return
    setParams(next, { replace: true, preventScrollReset: true })
    setSheet({ kind: "review" })
  }, [params, setParams, writable])
  const waiting = writable ? (summary?.datasets ?? []).reduce((sum, { pendingDrafts }) => sum + (pendingDrafts ?? 0), 0) : 0
  const tab = summary?.datasets.find(({ id }) => id === state.dataset)
  const writableDataset = writable && tab?.available === true && isDataset(state.dataset) ? state.dataset : null

  const [searchKey, setSearchKey] = useState(0)

  /** Anything but a page turn starts again from the first page. */
  // Merged onto the address as it is now, not as this render saw it: the router
  // commits a navigation a render later, so two quick changes (a tab, then a
  // search) would otherwise rebuild the address from the older one.
  const apply = (patch: Partial<ReferenceState> | ((latest: ReferenceState) => Partial<ReferenceState>), kind: ChangeKind) => {
    const latest = parseReferenceState(new URLSearchParams(window.location.search))
    const next = typeof patch === "function" ? patch(latest) : patch
    setParams(referenceParams({ ...latest, page: 1, ...next }), { replace: kind === "narrow", preventScrollReset: kind === "narrow" })
    return next
  }
  const controls: Controls = {
    change: (patch, kind = "narrow") => {
      // A tab, "Clear filters" or a coverage cell sets the search itself, so a
      // search still being typed would land on the wrong rows: drop it.
      if (apply(patch, kind).q !== undefined) setSearchKey((key) => key + 1)
    },
    search: (q) => void apply({ q }, "narrow"),
    searchKey,
    writable,
    env,
    openAnomalies: summary?.openAnomalies && Object.values(summary.openAnomalies).reduce((sum, count) => sum + count, 0),
    fix: writable ? (finding) => {
      const next = fixSheet(finding, { writable, started: env, active: activeEnv() })
      if (next !== null) setSheet(next)
    } : undefined,
    marked,
    onMarked: (next) => {
      setMarked(next)
      if (state.page !== 1) apply({}, "narrow")
    },
    edit: writable && isDataset(state.dataset) ? ((dataset) => (row, rows) => setSheet({ kind: "edit", dataset, row, rows }))(state.dataset) : undefined,
  }

  return (
    <div className="flex flex-col gap-5">
      <Header>
        {readOnly ? (
          <Chip tone="neutral">
            <LockSimple size={13} weight="bold" aria-hidden />
            Read only
          </Chip>
        ) : null}
        {summary && !mismatched && isDataset(state.dataset) ? <ExportMenu key={state.dataset} dataset={state.dataset} /> : null}
        {writableDataset === "corpus_files" ? (
          <Button variant="secondary" icon={<UploadSimple size={16} weight="bold" aria-hidden />} onClick={() => setSheet({ kind: "upload", dataset: "corpus_files" })}>
            Upload files
          </Button>
        ) : writableDataset !== null ? (
          <Button variant="secondary" icon={<UploadSimple size={16} weight="bold" aria-hidden />} onClick={() => setSheet({ kind: "import", dataset: writableDataset })}>
            Import file
          </Button>
        ) : null}
      </Header>
      {/* The summary carries the live release once the release routes ship; until then it reads as none. */}
      {env && summary && !mismatched ? <ReleaseStrip env={env} live={(summary as Partial<ReleaseSummary>).liveRelease ?? null} /> : null}
      {mismatched ? (
        <ErrorState heading="This isn't the environment you picked" body="Reload the page. If it happens again, stop and tell the team." action={{ label: "Reload", onClick: () => window.location.reload() }} />
      ) : (
        <Kept
          query={result}
          skeleton={
            <div className="flex flex-col gap-5">
              <CardGridSkeleton />
              <ListSkeleton rows={6} />
            </div>
          }
          error={{ heading: "We couldn't load the reference data", body: adminLoadFailureMessage }}
        >
          {(data) => <Screen summary={data} state={state} controls={controls} />}
        </Kept>
      )}
      {waiting > 0 ? (
        // Sticky inside the page, so at the end of the page it sits below the rows instead of over them.
        <div className="lm-ref-dock sticky bottom-4 z-sticky flex flex-wrap items-center gap-x-4 gap-y-2 rounded-tile px-5 py-3">
          <p className="m-0 min-w-0 flex-1 text-body-sm">
            <span className="font-mono font-bold tabular-nums">{waiting}</span> {waiting === 1 ? "change waits" : "changes wait"} for review in staging. Nothing is live until it's published.
          </p>
          <Button variant="primary" size="sm" onClick={() => setSheet({ kind: "review" })}>
            Review changes
          </Button>
        </div>
      ) : null}
      {/* Outside every loading state, so a refresh never takes an open sheet with it. */}
      {open !== null && !mismatched ? (
        <Suspense fallback={null}>
          {open.kind === "edit" ? (
            <RowEditor key={`${open.dataset} ${open.row.keyId} ${open.origin ?? "admin"}`} dataset={open.dataset} row={open.row} rows={open.rows} origin={open.origin} onClose={() => setSheet(null)} />
          ) : open.kind === "review" ? (
            <ReviewSheet onClose={() => setSheet(null)} />
          ) : open.kind === "upload" ? (
            <UploadPanel onClose={() => setSheet(null)} />
          ) : (
            <ImportDialog dataset={open.dataset} onClose={() => setSheet(null)} />
          )}
        </Suspense>
      ) : null}
    </div>
  )
}
