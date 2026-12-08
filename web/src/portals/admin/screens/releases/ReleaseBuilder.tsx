/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useReducer, useRef, useState, useSyncExternalStore } from "react"
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query"
import { ArrowRight } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import type { AdminEnv } from "@/lib/adminEnv"
import { referenceErrorCode, type DatasetId } from "@/lib/adminReference"
import { deleteTransfer, getReleaseSummary, getTransfer, previewTransfer, type ReleasePreview, type ReleaseSummary } from "@/lib/adminRelease"
import { ApiError } from "@/lib/api"
import { commitRelease, forgetTransfer, runTransfer, savedTransfer, type TransferIds } from "@/lib/releaseTransfer"
import { ConfirmFlow, useConfirmation } from "../../confirm/ConfirmFlow"
import { confirmCopy } from "../../confirm/confirmCopy"
import { useEnvSwitch } from "../../environment/useEnvSwitch"
import { DiffPreview } from "./DiffPreview"
import { DriftReview } from "./DriftReview"
import {
  acceptOf,
  builderReducer,
  changesView,
  commitBody,
  commitEvent,
  discardable,
  includable,
  confirmBusy,
  includeLocked,
  landedQuery,
  initialBuilder,
  progressText,
  releaseAction,
  releaseErrorText,
  releaseKeys,
  RELEASE_PREVIEWS,
  releaseResetKey,
  releaseSubject,
  transferLanded,
  type BuilderState,
  plural,
} from "./releaseModel"
import { ReleaseFooter } from "./ReleaseFooter"
import "./releases.css"

const EMPTY_PREVIEW: ReleasePreview = {
  previewSha256: "",
  nextReleaseNo: 0,
  label: "",
  counts: {},
  samples: [],
  checks: [],
  issues: [],
  impact: { students: 0, subjects: 0 },
  driftSha256: null,
  removalsSha256: null,
  committable: false,
}

function Flow({ staging, production, next }: { staging: ReleaseSummary | undefined; production: ReleaseSummary | undefined; next: string | null }) {
  const live = production?.liveRelease
  return (
    <div className="lm-rel-flow" role="group" aria-label="Release direction">
      <span className="lm-rel-node">
        <span className="lm-rel-led" data-env="staging" aria-hidden />
        Staging{staging ? <span className="font-normal text-on-surface-variant">· draft</span> : null}
      </span>
      <span className="lm-rel-arrow">
        <ArrowRight size={16} weight="bold" aria-hidden />
        {next ? <span>{next}</span> : null}
      </span>
      <span className="lm-rel-node">
        <span className="lm-rel-led" data-env="production" aria-hidden />
        Production
        <span className="font-normal text-on-surface-variant">· {live ? `${live.label} live` : "No release yet"}</span>
      </span>
    </div>
  )
}

function Progress({ state }: { state: Extract<BuilderState["transfer"], { phase: "running" }> }) {
  const p = state.progress
  const total = p ? p.chunksTotal + p.filesTotal : 0
  const done = p ? p.chunksDone + p.filesDone : 0
  return (
    <div className="flex flex-col gap-2" role="status">
      <p className="m-0 text-body-sm text-on-surface">{p ? progressText(p) : state.resume ? "Picking up where it stopped…" : "Freezing staging…"}</p>
      <div className="lm-rel-progress" aria-hidden>
        <i style={{ transform: `scaleX(${total > 0 ? done / total : 0})` }} />
      </div>
    </div>
  )
}

/**
 * Pick datasets, send a frozen copy of staging to production, review what
 * changes, then release through the confirmation kit (R16). Building and the
 * preview work from either environment; releasing needs production (R17).
 */
interface ReleaseBuilderProps {
  env: AdminEnv
  adminName: string
  /** Another confirmation (a rollback) is out: nothing here may be released. */
  locked?: boolean
  /** Told when this builder's confirmation is out, so the screen locks the rest. */
  onBusy?(busy: boolean): void
}

export function ReleaseBuilder({ env, adminName, locked = false, onBusy }: ReleaseBuilderProps) {
  const client = useQueryClient()
  const switchEnv = useEnvSwitch()
  const staging = useQuery({ queryKey: releaseKeys.summary("staging"), queryFn: ({ signal }) => getReleaseSummary("staging", { signal }) })
  const production = useQuery({ queryKey: releaseKeys.summary("production"), queryFn: ({ signal }) => getReleaseSummary("production", { signal }) })
  const [state, dispatch] = useReducer(builderReducer, null, () => initialBuilder(savedTransfer()))
  const [notice, setNotice] = useState<string | null>(null)
  const [abandoning, setAbandoning] = useState(false)
  const abandonment = useRef(false)
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [])

  const transferId = state.transfer.phase === "ready" ? state.transfer.transferId : null
  const accept = acceptOf(state.ticks)
  const previewQuery = useQuery({
    queryKey: releaseKeys.preview(transferId ?? "", accept),
    queryFn: ({ signal }) => previewTransfer(transferId ?? "", accept, { signal }),
    enabled: transferId !== null,
    retry: false,
    staleTime: Infinity,
    // Kept while a tick asks again, never across transfers.
    placeholderData: (previous, query) => (query?.queryKey[5] === transferId ? keepPreviousData(previous) : undefined),
  })
  const shown = transferId ? previewQuery.data : undefined
  const current = shown && !previewQuery.isPlaceholderData && !previewQuery.isFetching && !previewQuery.isError && !previewQuery.isStale ? shown : null

  useEffect(() => {
    if (current) dispatch({ type: "preview", preview: current })
  }, [current])

  // "Check again" asks after the transfer whose commit went out, whatever the screen shows since.
  const sent = useRef<string | null>(null)
  const controller = useConfirmation(
    {
      env: "production",
      submit: (signal) => {
        sent.current = transferId
        return commitRelease(transferId ?? "", commitBody(current ?? EMPTY_PREVIEW, state.ticks), { signal })
      },
      check: () => getTransfer(sent.current ?? transferId ?? "").then(transferLanded),
    },
    current && transferId ? releaseResetKey(transferId, current, accept) : "none",
  )
  // The toast that says a release landed outlives the preview it was confirmed on.
  const liveCopy = current ? confirmCopy(releaseSubject(current, state.ticks)) : null
  const confirmed = useRef(confirmCopy(releaseSubject(EMPTY_PREVIEW, state.ticks)))
  useEffect(() => {
    if (liveCopy) confirmed.current = liveCopy
  })
  const confirm = useSyncExternalStore(controller.subscribe, controller.getSnapshot, controller.getSnapshot).state
  const busy = confirmBusy(confirm)
  useEffect(() => onBusy?.(busy), [busy, onBusy])

  const handled = useRef(confirm)
  useEffect(() => {
    if (handled.current === confirm) return
    handled.current = confirm
    const event = commitEvent(confirm, savedTransfer())
    if (event === null) return
    if (event.type === "released" || event.type === "abandoned") forgetTransfer()
    if (event.type === "released") void client.invalidateQueries({ predicate: landedQuery })
    if (event.type === "stale") void client.invalidateQueries({ queryKey: RELEASE_PREVIEWS })
    dispatch(event)
  }, [confirm, client])

  function abandonQuietly(id: string | null) {
    if (id === null) return
    forgetTransfer()
    void deleteTransfer(id).catch(() => undefined)
  }

  function toggle(dataset: DatasetId) {
    if (abandonment.current || state.transfer.phase === "running" || busy) return
    abandonQuietly(discardable(state))
    setNotice(null)
    dispatch({ type: "toggle", dataset })
  }

  function start(resume?: TransferIds) {
    if (abandonment.current) return
    running.current?.abort()
    const halt = new AbortController()
    running.current = halt
    setNotice(null)
    dispatch({ type: "start", resume: resume !== undefined })
    runTransfer({ datasets: state.selected, signal: halt.signal, onProgress: (progress) => dispatch({ type: "progress", progress }), resume }).then(
      (transfer) => {
        if (transfer.status === "open") return dispatch({ type: "ready", transferId: transfer.id })
        forgetTransfer()
        dispatch({ type: "abandoned" })
        setNotice(transfer.status === "committed" ? "That release already reached production. It is in the history below." : "That transfer was abandoned. Prepare the release again.")
        void client.invalidateQueries({ predicate: landedQuery })
      },
      (error: unknown) => dispatch({ type: "failed", ids: savedTransfer(), error }),
    )
  }

  async function abandon(ids: TransferIds) {
    if (abandonment.current) return
    abandonment.current = true
    setAbandoning(true)
    try {
      try {
        await deleteTransfer(ids.transferId)
      } catch (error) {
        const code = referenceErrorCode(error)
        const gone = code === "transfer_closed" || (error instanceof ApiError && error.status === 404)
        if (!gone) return setNotice(releaseErrorText(error))
      }
      if (savedTransfer()?.transferId === ids.transferId) forgetTransfer()
      setNotice(null)
      dispatch({ type: "abandoned" })
    } finally {
      abandonment.current = false
      setAbandoning(false)
    }
  }

  const items = staging.data ? includable(staging.data) : []
  const next = current?.label ?? null
  const action = current ? releaseAction(env, current, state.ticks) : null
  const { transfer } = state
  const view = changesView(state)

  return (
    <section aria-labelledby="release-builder" className="lm-rel-panel flex flex-col gap-5 rounded-card p-4 shell-sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="release-builder" className="m-0 text-dense-lg font-bold text-on-surface">
          New release
        </h2>
        <Flow staging={staging.data} production={production.data} next={next} />
      </div>

      <div className="grid gap-5 shell-lg:grid-cols-[minmax(0,320px)_minmax(0,1fr)]">
        <fieldset className="m-0 flex min-w-0 flex-col gap-1 border-0 p-0" disabled={includeLocked(transfer, busy || locked || abandoning)}>
          <legend className="mb-2 text-dense-sm font-semibold uppercase tracking-wide text-on-surface-variant">Include</legend>
          {staging.isError ? (
            <p role="alert" className="m-0 text-body-sm text-error">
              We couldn't read staging. {releaseErrorText(staging.error)}
            </p>
          ) : !staging.data ? (
            <p className="m-0 text-body-sm text-on-surface-variant">Loading staging…</p>
          ) : (
            items.map((item) => (
              <div key={item.id} className="lm-rel-item" data-disabled={item.empty}>
                <Checkbox label={item.label} checked={state.selected.includes(item.id)} disabled={item.empty} onChange={() => toggle(item.id)} />
                <span />
                <span className="text-right text-dense-sm tabular-nums text-on-surface-variant">
                  {item.empty ? "No rows in staging" : plural(item.count, "row")}
                  {item.held > 0 ? <span className="block">{plural(item.held, "draft")} held back</span> : null}
                </span>
              </div>
            ))
          )}
        </fieldset>

        <div className="flex min-w-0 flex-col gap-4">
          <h3 className="m-0 text-dense-sm font-semibold uppercase tracking-wide text-on-surface-variant">What changes</h3>
          {notice ? (
            <p role="status" className="m-0 text-body-sm text-on-surface">
              {notice}
            </p>
          ) : null}
          {view === "interrupted" && transfer.phase === "interrupted" ? (
            <div role="alert" className="flex flex-col items-start gap-3">
              <p className="m-0 text-body-sm text-on-surface">
                {transfer.error === null ? "A release you started was not finished. Production keeps what arrived." : `The transfer stopped. ${releaseErrorText(transfer.error)}`}
              </p>
              <div className="flex flex-wrap gap-2">
                <Button variant="primary" size="sm" disabled={abandoning} onClick={() => start(transfer.ids)}>
                  Resume
                </Button>
                <Button variant="ghost" size="sm" loading={abandoning} onClick={() => void abandon(transfer.ids)}>
                  Abandon
                </Button>
              </div>
            </div>
          ) : view === "running" && transfer.phase === "running" ? (
            <div className="flex flex-col items-start gap-3">
              <Progress state={transfer} />
              <Button variant="ghost" size="sm" onClick={() => running.current?.abort()}>
                Stop
              </Button>
            </div>
          ) : view === "pick" ? (
            <p className="m-0 text-body-sm text-on-surface-variant">Pick at least one dataset to see what changes.</p>
          ) : view === "prepare" ? (
            <div className="flex flex-col items-start gap-3">
              {transfer.phase === "failed" ? (
                <p role="alert" className="m-0 text-body-sm text-error">
                  {releaseErrorText(transfer.error)}
                </p>
              ) : (
                <p className="m-0 max-w-prose text-body-sm text-on-surface-variant">Lemely freezes staging and sends a copy to production. Nothing changes in production until you release it.</p>
              )}
              <Button variant="secondary" onClick={() => start()}>
                {transfer.phase === "failed" ? "Try again" : "Prepare the release"}
              </Button>
            </div>
          ) : previewQuery.isError ? (
            <div role="alert" className="flex flex-col items-start gap-3">
              <p className="m-0 text-body-sm text-error">{releaseErrorText(previewQuery.error)}</p>
              <Button variant="secondary" size="sm" loading={previewQuery.isFetching} onClick={() => void previewQuery.refetch()}>
                Try again
              </Button>
            </div>
          ) : !shown ? (
            <p role="status" className="m-0 text-body-sm text-on-surface-variant">
              Comparing with production…
            </p>
          ) : (
            <>
              <DiffPreview preview={shown} />
              <DriftReview preview={shown} transferId={transferId ?? ""} ticks={state.ticks} onTick={(list, hash) => dispatch({ type: "tick", list, hash })} />
            </>
          )}
        </div>
      </div>

      {shown && transferId ? (
        <ReleaseFooter
          preview={shown}
          action={action}
          busy={busy || locked}
          highAnomalies={staging.data?.openAnomalies?.high}
          onRelease={controller.open}
          onSwitch={(pressed) => void switchEnv("production", pressed)}
        />
      ) : null}

      <ConfirmFlow controller={controller} copy={liveCopy ?? confirmed.current} adminName={adminName} />
    </section>
  )
}
