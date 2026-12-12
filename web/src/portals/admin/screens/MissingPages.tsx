/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Card, CardBody } from "@/components/ui/card"
import { Chip } from "@/components/ui/chip"
import { Modal } from "@/components/ui/modal"
import { Eyebrow } from "@/components/ui/primitives"
import { ProgressBar } from "@/components/ui/progress-bar"
import { QueryState } from "@/components/ui/query-state"
import { CardGridSkeleton, ListSkeleton } from "@/components/ui/loading-shapes"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import {
  BLOCKED_COPY,
  BUSY_COPY,
  DRAIN_PENDING_COPY,
  NOTHING_LEFT_COPY,
  STALE_COPY,
  previewFailure,
  REASON_MAX,
  SWITCH_COPY,
  SWITCH_ORDER,
  UNAVAILABLE_COPY,
  ZERO_TOTALS,
  doneLines,
  drainOnce,
  getDrainPreview,
  getMissingPages,
  getMissingPagesHistory,
  historyAction,
  historyWhen,
  historyWho,
  isNotBuilt,
  lastChanged,
  previewLines,
  progressLabel,
  progressPercent,
  reasonProblem,
  runDrain,
  setSwitch,
  switchFailureMessage,
  switchEffect,
  switchStatus,
  type DrainPreview,
  type DrainProgress,
  type DrainTotals,
  type FeatureSwitch,
  type HistoryRow,
  type MissingPagesState,
  type SwitchName,
} from "@/lib/missing-pages-api"

/*
 * Platform admin: the missing-pages switches (design v17 §6.2).
 *
 * Two switches, main and multiple-choice. Turning one off stops new work at once and leaves
 * a clear-out to do; the clear-out withdraws what students can see and adds an in-app notice
 * on the paper. Every change asks for a reason, and the history below records it.
 *
 * Split into a container (`MissingPages`: server state, dialogs, the drain loop) and pure
 * parts (`MissingPagesView`, `SwitchDialogBody`, `DrainDialogBody`) so tests can render every
 * state without a backend or a portal.
 */

const KEY = ["admin", "missing-pages"] as const
const previewKey = (name: SwitchName) => [...KEY, "preview", name] as const

// ── Pure view ────────────────────────────────────────────────────────────────

export interface SwitchExtra {
  /** Papers still to clear out, once the preview has loaded. */
  toClear?: number
  /** Clearing out from here isn't available yet (the server answered 501). */
  unavailable?: boolean
  /** The preview says nothing is left to clear out. */
  nothingLeft?: boolean
}

export interface MissingPagesViewProps {
  state: MissingPagesState
  extra?: Partial<Record<SwitchName, SwitchExtra>>
  /** History rows loaded after the first page. */
  moreRows?: HistoryRow[]
  hasMore: boolean
  loadingMore?: boolean
  loadMoreError?: string | null
  onLoadMore: () => void
  onToggle: (name: SwitchName, next: boolean) => void
  onClearOut: (name: SwitchName) => void
}

export function MissingPagesView({
  state,
  extra = {},
  moreRows = [],
  hasMore,
  loadingMore,
  loadMoreError,
  onLoadMore,
  onToggle,
  onClearOut,
}: MissingPagesViewProps) {
  const byName = new Map(state.switches.map((s) => [s.name, s]))
  const switches = SWITCH_ORDER.map((n) => byName.get(n)).filter((s): s is FeatureSwitch => Boolean(s))
  const mainOff = byName.get("missing_pages")?.enabled === false
  const rows = [...state.history.rows, ...moreRows]

  return (
    <div className="flex flex-col gap-6">
      <Header />
      <section aria-labelledby="mp-switches" className="flex flex-col gap-3">
        <h2 id="mp-switches" className="sr-only">
          Switches
        </h2>
        <div className="grid gap-4 lg:grid-cols-2">
          {switches.map((s) => (
            <SwitchCard
              key={s.name}
              sw={s}
              extra={extra[s.name] ?? {}}
              mainOff={s.name === "missing_pages_mcq" && mainOff}
              onToggle={(next) => onToggle(s.name, next)}
              onClearOut={() => onClearOut(s.name)}
            />
          ))}
        </div>
      </section>
      <HistorySection
        rows={rows}
        hasMore={hasMore}
        loadingMore={loadingMore}
        loadMoreError={loadMoreError}
        onLoadMore={onLoadMore}
      />
    </div>
  )
}

function Header() {
  return (
    <header className="flex flex-col gap-1.5">
      <Eyebrow>Platform admin</Eyebrow>
      <h1 className="text-display-lg text-on-surface">Missing-pages marking</h1>
      <p className="max-w-prose text-body-md text-on-surface-variant">
        Turn missing-pages marking on or off for every school, and clear out its results after
        turning it off.
      </p>
    </header>
  )
}

function SwitchCard({
  sw,
  extra,
  mainOff,
  onToggle,
  onClearOut,
}: {
  sw: FeatureSwitch
  extra: SwitchExtra
  mainOff: boolean
  onToggle: (next: boolean) => void
  onClearOut: () => void
}) {
  const copy = SWITCH_COPY[sw.name]
  const status = switchStatus(sw)
  return (
    <Card>
      <CardBody className="flex h-full flex-col gap-4">
        <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
          <div className="flex min-w-48 flex-1 flex-col gap-1">
            <h3 className="m-0 text-title text-on-surface">{copy.title}</h3>
            <p className="m-0 text-body-sm text-on-surface-variant">{lastChanged(sw)}</p>
          </div>
          <Chip tone={status.tone} className="shrink-0">
            {status.label}
          </Chip>
        </div>
        <p className="m-0 max-w-prose text-body-md text-on-surface">{copy.body}</p>
        {mainOff && sw.enabled ? (
          <p className="m-0 text-body-sm text-on-surface-variant">
            The main switch is off, so this has no effect right now.
          </p>
        ) : null}
        <Switch
          label={sw.enabled ? "On" : "Off"}
          description={sw.enabled ? `Turn off ${copy.short.toLowerCase()}` : `Turn on ${copy.short.toLowerCase()}`}
          checked={sw.enabled}
          onCheckedChange={onToggle}
          aria-label={`${copy.title}: ${sw.enabled ? "on" : "off"}`}
          className="pointer-coarse:my-2"
        />
        {sw.draining && extra.nothingLeft ? (
          <p className="mt-auto mb-0 rounded-lg border border-outline-variant bg-surface-container-low p-4 text-body-md text-on-surface">
            {NOTHING_LEFT_COPY}
          </p>
        ) : sw.draining ? (
          <div className="mt-auto flex flex-col gap-2 rounded-lg border border-outline-variant bg-surface-container-low p-4">
            <p className="m-0 text-body-md text-on-surface">
              {typeof extra.toClear === "number"
                ? `${extra.toClear.toLocaleString("en-GB")} ${extra.toClear === 1 ? "paper" : "papers"} still to clear out from the last time this was on.`
                : "Results from the last time this was on still need clearing out."}
            </p>
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="secondary" className="min-h-11" disabled={extra.unavailable} onClick={onClearOut}>
                Clear out
              </Button>
              {extra.unavailable ? (
                <span className="text-body-sm text-on-surface-variant">{UNAVAILABLE_COPY}</span>
              ) : null}
            </div>
          </div>
        ) : null}
      </CardBody>
    </Card>
  )
}

function HistorySection({
  rows,
  hasMore,
  loadingMore,
  loadMoreError,
  onLoadMore,
}: {
  rows: HistoryRow[]
  hasMore: boolean
  loadingMore?: boolean
  loadMoreError?: string | null
  onLoadMore: () => void
}) {
  return (
    <section aria-labelledby="mp-history" className="flex flex-col gap-3">
      <h2 id="mp-history" className="m-0 text-title text-on-surface">
        History
      </h2>
      {rows.length === 0 ? (
        <div className="flex flex-col gap-2 rounded-lg border border-outline-variant bg-surface-container-lowest p-6">
          <p className="m-0 text-body-lg font-medium text-on-surface">Nothing has changed yet</p>
          <p className="m-0 max-w-prose text-body-md text-on-surface-variant">
            Missing-pages marking lets Lemely mark a paper when some pages weren't uploaded: it
            marks the questions it can see and shows which ones are missing. Both switches start
            off. Each time someone turns one on or off, or clears out results, it appears here
            with their reason.
          </p>
        </div>
      ) : (
        <ol className="m-0 flex list-none flex-col divide-y divide-outline-variant rounded-lg border border-outline-variant bg-surface-container-lowest p-0">
          {rows.map((row) => (
            <li key={row.id} className="flex flex-col gap-1 px-4 py-3">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                <p className="m-0 text-body-md font-medium text-on-surface">
                  {historyAction(row)}
                  <span className="font-normal text-on-surface-variant"> · {SWITCH_COPY[row.switch]?.short ?? "Missing-pages marking"}</span>
                </p>
                <p className="m-0 text-body-sm text-on-surface-variant">
                  {historyWho(row)} · <time dateTime={row.at}>{historyWhen(row)}</time>
                </p>
              </div>
              <p className="m-0 break-words text-body-sm text-on-surface">“{row.reason}”</p>
            </li>
          ))}
        </ol>
      )}
      {loadMoreError ? (
        <p role="alert" className="m-0 text-body-sm text-error">
          {loadMoreError}
        </p>
      ) : null}
      {hasMore ? (
        <div>
          <Button variant="secondary" className="min-h-11" loading={loadingMore} onClick={onLoadMore}>
            Load more
          </Button>
        </div>
      ) : null}
    </section>
  )
}

// ── Switch dialog ────────────────────────────────────────────────────────────

export function SwitchDialogBody({
  name,
  next,
  blockedByDrain,
  reason,
  onReason,
  error,
}: {
  name: SwitchName
  next: boolean
  /** Turning on while results still need clearing out. */
  blockedByDrain: boolean
  reason: string
  onReason: (v: string) => void
  error?: string | null
}) {
  if (blockedByDrain) {
    return <p className="m-0 text-body-md text-on-surface">{DRAIN_PENDING_COPY}</p>
  }
  const problem = reasonProblem(reason)
  return (
    <div className="flex flex-col gap-4">
      <p className="m-0 text-body-md text-on-surface">{switchEffect(name, next)}</p>
      <Textarea
        label="Reason"
        value={reason}
        rows={3}
        maxLength={REASON_MAX}
        onChange={(e) => onReason(e.target.value)}
        hint="Required. Shown in the history."
        error={reason.trim() !== "" && problem ? problem : undefined}
      />
      {error ? (
        <p role="alert" className="m-0 text-body-sm text-error">
          {error}
        </p>
      ) : null}
    </div>
  )
}

function SwitchDialog({
  target,
  onClose,
  onDone,
}: {
  target: { sw: FeatureSwitch; next: boolean }
  onClose: () => void
  onDone: () => void
}) {
  const [reason, setReason] = useState("")
  const [drainPending, setDrainPending] = useState(target.next && target.sw.draining)
  const { sw, next } = target
  const mutation = useMutation({
    mutationFn: () => setSwitch(sw.name, next, reason),
    onSuccess: onDone,
    onError: (err) => {
      if (switchFailureMessage(err) === DRAIN_PENDING_COPY) setDrainPending(true)
    },
  })
  const copy = SWITCH_COPY[sw.name]
  const title = drainPending
    ? `Clear out first`
    : `Turn ${next ? "on" : "off"} ${copy.short.toLowerCase()}?`
  const problem = reasonProblem(reason)
  return (
    <Modal
      open
      onClose={onClose}
      dismissible={!mutation.isPending}
      hideCloseButton
      size="md"
      title={title}
      footer={
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant={drainPending ? "primary" : "secondary"} className="min-h-11" onClick={onClose} disabled={mutation.isPending}>
            {drainPending ? "Close" : "Keep it " + (sw.enabled ? "on" : "off")}
          </Button>
          {drainPending ? null : (
            <Button
              variant="primary"
              className="min-h-11"
              loading={mutation.isPending}
              disabled={problem !== null}
              onClick={() => mutation.mutate()}
            >
              {next ? "Turn on" : "Turn off"}
            </Button>
          )}
        </div>
      }
    >
      <SwitchDialogBody
        name={sw.name}
        next={next}
        blockedByDrain={drainPending}
        reason={reason}
        onReason={setReason}
        error={mutation.isError && !drainPending ? switchFailureMessage(mutation.error) : null}
      />
    </Modal>
  )
}

// ── Drain dialog ─────────────────────────────────────────────────────────────

export type DrainPhase =
  | { kind: "preview" }
  | { kind: "preview-error"; message: string }
  | { kind: "preview-busy" }
  /** `stale`: the switch changed under an earlier preview; these are fresh numbers. */
  | { kind: "confirm"; preview: DrainPreview; stale?: boolean }
  | { kind: "running"; progress: DrainProgress | null }
  | { kind: "done"; totals: DrainTotals }
  | { kind: "nothing" }
  | { kind: "blocked"; blockers: number; totals: DrainTotals }
  | { kind: "busy"; totals: DrainTotals }
  | { kind: "unavailable" }
  | { kind: "failed"; totals: DrainTotals }

export function DrainDialogBody({
  name,
  phase,
  reason,
  onReason,
}: {
  name: SwitchName
  phase: DrainPhase
  reason: string
  onReason: (v: string) => void
}) {
  const scope = SWITCH_COPY[name].short.toLowerCase()
  switch (phase.kind) {
    case "preview":
      return (
        <div className="flex flex-col gap-3" aria-busy="true">
          <p className="m-0 text-body-md text-on-surface-variant">Counting what will be cleared out…</p>
          <ProgressBar indeterminate ariaLabel="Counting what will be cleared out" />
        </div>
      )
    case "preview-busy":
      return (
        <p role="alert" className="m-0 text-body-md text-on-surface">
          Lemely is busy with these papers right now, so the counts couldn't load. Nothing has changed. Try again in a few seconds.
        </p>
      )
    case "preview-error":
      return (
        <p role="alert" className="m-0 text-body-md text-error">
          {phase.message}
        </p>
      )
    case "confirm": {
      const p = phase.preview
      const problem = reasonProblem(reason)
      return (
        <div className="flex flex-col gap-4">
          {phase.stale ? (
            <p role="alert" className="m-0 rounded-lg bg-tertiary-container px-4 py-3 text-body-sm text-on-tertiary-container">
              {STALE_COPY}
            </p>
          ) : null}
          <p className="m-0 text-body-md text-on-surface">
            This clears out results from {scope} on{" "}
            {p.records.toLocaleString("en-GB")} {p.records === 1 ? "paper" : "papers"}:
          </p>
          <ul className="m-0 flex list-disc flex-col gap-1.5 ps-5 text-body-md text-on-surface">
            {previewLines(p).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          {p.blockers > 0 ? (
            <p className="m-0 rounded-lg bg-tertiary-container px-4 py-3 text-body-sm text-on-tertiary-container">
              {BLOCKED_COPY(p.blockers)}
            </p>
          ) : null}
          <Textarea
            label="Reason"
            value={reason}
            rows={3}
            maxLength={REASON_MAX}
            onChange={(e) => onReason(e.target.value)}
            hint="Required. Shown in the history."
            error={reason.trim() !== "" && problem ? problem : undefined}
          />
        </div>
      )
    }
    case "running":
      return (
        <div className="flex flex-col gap-3" aria-live="polite">
          <p className="m-0 text-body-md text-on-surface">
            Clearing out. Keep this open until it finishes. If it closes, nothing is lost: press
            Clear out again and it carries on.
          </p>
          {phase.progress ? (
            <ProgressBar value={progressPercent(phase.progress)} label={progressLabel(phase.progress)} />
          ) : (
            <ProgressBar indeterminate ariaLabel="Clearing out" />
          )}
        </div>
      )
    case "done":
      return (
        <div className="flex flex-col gap-3" aria-live="polite">
          <p className="m-0 text-body-md font-medium text-on-surface">All cleared out.</p>
          <ul className="m-0 flex list-disc flex-col gap-1.5 ps-5 text-body-md text-on-surface">
            {doneLines(phase.totals).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <p className="m-0 text-body-sm text-on-surface-variant">You can turn the switch back on when you're ready.</p>
        </div>
      )
    case "nothing":
      return <p className="m-0 text-body-md text-on-surface">{NOTHING_LEFT_COPY}</p>
    case "blocked":
      return (
        <p role="alert" className="m-0 text-body-md text-on-surface">
          {BLOCKED_COPY(phase.blockers)}
        </p>
      )
    case "busy":
      return (
        <p role="alert" className="m-0 text-body-md text-on-surface">
          {BUSY_COPY}
        </p>
      )
    case "unavailable":
      return <p className="m-0 text-body-md text-on-surface">{UNAVAILABLE_COPY} Nothing was cleared out.</p>
    case "failed":
      return (
        <p role="alert" className="m-0 text-body-md text-on-surface">
          That stopped before it finished.{" "}
          {phase.totals.records > 0 ? `${phase.totals.records.toLocaleString("en-GB")} papers were cleared out. ` : ""}
          Nothing was lost. Try again and it carries on where it stopped.
        </p>
      )
  }
}

function DrainDialog({
  name,
  onClose,
  onUnavailable,
  onChanged,
}: {
  name: SwitchName
  onClose: () => void
  onUnavailable: () => void
  onChanged: () => void
}) {
  const [phase, setPhase] = useState<DrainPhase>({ kind: "preview" })
  const [reason, setReason] = useState("")
  const closed = useRef(false)
  const totalsRef = useRef<DrainTotals>(ZERO_TOTALS)
  // Every drain call names the epoch of the preview the admin confirmed.
  const epochRef = useRef<number | null>(null)

  const showPreview = (preview: DrainPreview, stale = false) => {
    epochRef.current = preview.epoch
    setPhase(preview.pending ? { kind: "confirm", preview, stale } : { kind: "nothing" })
  }

  const previewFailed = (err: unknown) => {
    if (isNotBuilt(err)) {
      onUnavailable()
      setPhase({ kind: "unavailable" })
      return
    }
    const failure = previewFailure(err)
    setPhase(
      failure.kind === "busy"
        ? { kind: "preview-busy" }
        : failure.kind === "nothing"
          ? { kind: "nothing" }
          : { kind: "preview-error", message: adminLoadFailureMessage(err) },
    )
  }

  async function loadPreview(stale = false) {
    setPhase({ kind: "preview" })
    try {
      const preview = await getDrainPreview(name)
      if (!closed.current) showPreview(preview, stale)
    } catch (err) {
      if (!closed.current) previewFailed(err)
    }
  }

  useEffect(() => {
    closed.current = false
    void loadPreview()
    return () => {
      closed.current = true
    }
  }, [name]) // eslint-disable-line react-hooks/exhaustive-deps

  async function start() {
    const epoch = epochRef.current
    if (epoch === null) return
    setPhase({ kind: "running", progress: null })
    const outcome = await runDrain(
      () => drainOnce(name, reason, epoch),
      (progress) => {
        totalsRef.current = progress.totals
        if (!closed.current) setPhase({ kind: "running", progress })
      },
      { start: totalsRef.current, isCancelled: () => closed.current },
    )
    if (outcome.totals.records > 0 || outcome.kind === "done" || outcome.kind === "nothing" || outcome.kind === "stale") onChanged()
    if (closed.current) return
    if (outcome.kind === "stale") {
      // A new shutdown: start counting again from fresh numbers, and let the admin decide.
      totalsRef.current = ZERO_TOTALS
      await loadPreview(true)
      return
    }
    if (outcome.kind === "unavailable") onUnavailable()
    if (outcome.kind === "cancelled") return
    setPhase(
      outcome.kind === "failed"
        ? { kind: "failed", totals: outcome.totals }
        : outcome.kind === "unavailable"
          ? { kind: "unavailable" }
          : outcome.kind === "nothing"
            ? { kind: "nothing" }
            : outcome,
    )
  }

  const running = phase.kind === "running"
  const canStart = phase.kind === "confirm" && reasonProblem(reason) === null && phase.preview.blockers === 0
  const canRetry = phase.kind === "busy" || phase.kind === "failed" || phase.kind === "blocked"
  const canReload = phase.kind === "preview-busy" || phase.kind === "preview-error"
  const finished = phase.kind === "done" || phase.kind === "nothing" || phase.kind === "unavailable"
  const scope = SWITCH_COPY[name].short.toLowerCase()

  return (
    <Modal
      open
      onClose={onClose}
      dismissible={!running}
      hideCloseButton
      size="md"
      title={phase.kind === "done" ? "Cleared out" : `Clear out ${scope}?`}
      footer={
        <div className="flex flex-wrap justify-end gap-2">
          <Button
            variant={finished ? "primary" : "secondary"}
            className="min-h-11"
            onClick={onClose}
            disabled={running}
          >
            {finished ? "Close" : canRetry ? "Stop for now" : "Keep everything"}
          </Button>
          {phase.kind === "confirm" || running ? (
            <Button variant="primary" className="min-h-11" loading={running} disabled={!canStart && !running} onClick={() => void start()}>
              {running ? "Clearing out" : "Clear out"}
            </Button>
          ) : null}
          {canRetry || canReload ? (
            <Button variant="primary" className="min-h-11" onClick={() => void (canReload ? loadPreview() : start())}>
              Try again
            </Button>
          ) : null}
        </div>
      }
    >
      <DrainDialogBody name={name} phase={phase} reason={reason} onReason={setReason} />
    </Modal>
  )
}

// ── Container ────────────────────────────────────────────────────────────────

function useSwitchPreview(sw: FeatureSwitch | undefined) {
  const name = sw?.name ?? "missing_pages"
  return useQuery({
    queryKey: previewKey(name),
    queryFn: () => getDrainPreview(name),
    enabled: Boolean(sw?.draining),
    retry: false,
  })
}

export function MissingPages() {
  const queryClient = useQueryClient()
  const result = useQuery({ queryKey: KEY, queryFn: getMissingPages })
  const [more, setMore] = useState<{ rows: HistoryRow[]; cursor: string | null } | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null)
  const [switchTarget, setSwitchTarget] = useState<{ sw: FeatureSwitch; next: boolean } | null>(null)
  const [drainTarget, setDrainTarget] = useState<SwitchName | null>(null)
  const [unavailable, setUnavailable] = useState<Partial<Record<SwitchName, boolean>>>({})

  const switches = result.data?.switches ?? []
  const main = switches.find((s) => s.name === "missing_pages")
  const mcq = switches.find((s) => s.name === "missing_pages_mcq")
  const mainPreview = useSwitchPreview(main)
  const mcqPreview = useSwitchPreview(mcq)

  // A fresh first page (after any change) starts the "load more" list again.
  useEffect(() => setMore(null), [result.data?.history])

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: KEY })
  }

  const extraFor = (name: SwitchName, q: typeof mainPreview): SwitchExtra => ({
    toClear: q.data?.records,
    unavailable: unavailable[name] || isNotBuilt(q.error),
    nothingLeft: q.data?.pending === false,
  })

  async function loadMore(cursor: string | null) {
    if (!cursor) return
    setLoadingMore(true)
    setLoadMoreError(null)
    try {
      const page = await getMissingPagesHistory(cursor)
      setMore((m) => ({ rows: [...(m?.rows ?? []), ...page.rows], cursor: page.nextCursor }))
    } catch (err) {
      setLoadMoreError(`Couldn't load more history. ${adminLoadFailureMessage(err)}`)
    } finally {
      setLoadingMore(false)
    }
  }

  return (
    <>
      <QueryState
        query={result}
        srHeading="Missing-pages marking"
        skeleton={
          <div className="flex flex-col gap-6">
            <Header />
            <CardGridSkeleton count={2} />
            <ListSkeleton rows={4} />
          </div>
        }
        error={{ heading: "We couldn't load the missing-pages switches", body: adminLoadFailureMessage }}
      >
        {(data) => {
          const cursor = more ? more.cursor : data.history.nextCursor
          return (
            <MissingPagesView
              state={data}
              extra={{
                missing_pages: extraFor("missing_pages", mainPreview),
                missing_pages_mcq: extraFor("missing_pages_mcq", mcqPreview),
              }}
              moreRows={more?.rows}
              hasMore={Boolean(cursor)}
              loadingMore={loadingMore}
              loadMoreError={loadMoreError}
              onLoadMore={() => void loadMore(cursor)}
              onToggle={(name, next) => {
                const sw = data.switches.find((s) => s.name === name)
                if (sw) setSwitchTarget({ sw, next })
              }}
              onClearOut={setDrainTarget}
            />
          )
        }}
      </QueryState>
      {switchTarget ? (
        <SwitchDialog
          target={switchTarget}
          onClose={() => setSwitchTarget(null)}
          onDone={() => {
            setSwitchTarget(null)
            refresh()
          }}
        />
      ) : null}
      {drainTarget ? (
        <DrainDialog
          name={drainTarget}
          onClose={() => setDrainTarget(null)}
          onUnavailable={() => setUnavailable((u) => ({ ...u, [drainTarget]: true }))}
          onChanged={refresh}
        />
      ) : null}
    </>
  )
}
