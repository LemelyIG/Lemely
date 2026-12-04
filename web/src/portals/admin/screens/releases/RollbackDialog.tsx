/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Modal } from "@/components/ui/modal"
import type { AdminEnv } from "@/lib/adminEnv"
import { listReleaseChangesets, previewRollback, previewWait, type RollbackPreview } from "@/lib/adminRelease"
import { undoRelease } from "@/lib/releaseTransfer"
import { ConfirmFlow, useConfirmation } from "../../confirm/ConfirmFlow"
import { blockedWhy, confirmCopy } from "../../confirm/confirmCopy"
import { DATASET_LABEL } from "../reference/referenceModel"
import {
  releaseErrorText,
  releaseKeys,
  rollbackBody,
  rollbackLanded,
  rollbackOptions,
  rollbackResetKey,
  rollbackSubject,
  type HistoryAction,
  type RollbackChoice,
  landedQuery,
  choiceOn,
  confirmBusy,
  createRequestIds,
  rollbackReload,
} from "./releaseModel"

/** Seconds left before a refused preview may be asked again. */
function useWait(error: unknown): number {
  const [left, setLeft] = useState(0)
  useEffect(() => {
    const wait = previewWait(error)
    if (wait === null) return setLeft(0)
    setLeft(wait)
    const timer = setInterval(() => setLeft((s) => Math.max(0, s - 1)), 1000)
    return () => clearInterval(timer)
  }, [error])
  return left
}

const EMPTY: RollbackPreview = { previewSha256: "", counts: { undoable: 0, blocked: 0 }, blocked: [] }

interface RollbackDialogProps {
  /** The active environment: the dialog exists only in production (R17). */
  env: AdminEnv
  action: HistoryAction
  adminName: string
  onClose: () => void
  /** True while the rollback is under way (its window, sending, unanswered). */
  onBusy?(busy: boolean): void
}

/**
 * Production's rollback or restore of one release (plan Task 12). The preview
 * says which rows can go back; all-or-nothing unless some are blocked, and the
 * rest only by an explicit choice. The same waits as a release follow (R16).
 */
export function RollbackDialog(props: RollbackDialogProps) {
  return props.env === "production" ? <ProductionRollback {...props} /> : null
}

function ProductionRollback({ action, adminName, onClose: close, onBusy }: RollbackDialogProps) {
  const client = useQueryClient()
  const previewKey = releaseKeys.rollbackPreview(action.target)
  const result = useQuery({
    queryKey: previewKey,
    // No abort signal and a gcTime above 0: a remount (StrictMode, a parent
    // re-render) joins the preview already asked for. Production allows one
    // preview in flight per admin and keeps working on an aborted one, so a
    // second request would come back 429.
    queryFn: () => previewRollback(action.target, "production"),
    retry: false,
    gcTime: 30_000,
    // Asked again only on purpose (Try again, a stale refusal). A refetch on
    // its own (reconnect, focus) after a rollback landed would move the hash,
    // and with it the choice and the request identity being confirmed.
    staleTime: Infinity,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  })
  // Closing drops the preview, so the next opening asks production again.
  const { target } = action
  const onClose = useCallback(() => {
    client.removeQueries({ queryKey: releaseKeys.rollbackPreview(target), exact: true })
    close()
  }, [client, target, close])
  const preview = result.data
  const wait = useWait(result.error)

  // The choice belongs to the preview it was made on.
  const [picked, setPicked] = useState<{ sha: string | null; choice: RollbackChoice | null }>({ sha: null, choice: null })
  const choice = preview ? choiceOn(picked, preview) : null
  const resetKey = preview ? rollbackResetKey(action.target, preview, choice ?? "full") : "loading"

  // One request identity per preview and choice: a retry repeats it, a new choice makes a new one.
  const [ids] = useState(createRequestIds)
  const requestId = ids.idFor(resetKey)

  const shown = preview ?? EMPTY
  const controller = useConfirmation(
    {
      env: "production",
      submit: (signal) => {
        ids.sent(requestId)
        return undoRelease(action.target, rollbackBody(requestId, shown, choice ?? "full"), { signal })
      },
      // The request that went out, even if the preview moved since.
      check: async () => {
        const page = await listReleaseChangesets(1, "production")
        void client.invalidateQueries({ predicate: landedQuery })
        return rollbackLanded(page.rows, ids.lookup(resetKey))
      },
    },
    resetKey,
  )
  const { state } = useSyncExternalStore(controller.subscribe, controller.getSnapshot, controller.getSnapshot)

  const busy = confirmBusy(state)
  useEffect(() => {
    onBusy?.(busy)
    // Closed (or unmounted) mid-way: nothing is under way any more.
    return () => onBusy?.(false)
  }, [busy, onBusy])

  // Landed: history and the live release move. Stale: a new preview, a new choice.
  const [finished, setFinished] = useState(false)
  const handled = useRef(state)
  const { refetch } = result
  useEffect(() => {
    if (handled.current === state) return
    handled.current = state
    if (state.phase === "done") {
      setFinished(true)
      void client.invalidateQueries({ predicate: landedQuery })
    }
    if (state.phase === "idle" && finished) onClose()
    if (rollbackReload(state)) {
      setPicked({ sha: null, choice: null })
      void refetch()
    }
  }, [state, finished, client, onClose, refetch])

  const options = rollbackOptions(shown)
  const subject = rollbackSubject(action.op, action.label, shown, choice ?? "full")
  const named = subject.op === "release" ? [] : subject.blocked
  const verb = action.op === "rollback" ? "Roll back" : "Restore"
  const reviewing = state.phase === "idle" || state.phase === "cancelled" || state.phase === "failed"
  const undoable = shown.counts.undoable

  return (
    <>
      <Modal
        open={reviewing && !finished}
        onClose={onClose}
        size="md"
        title={`${verb} ${action.label}`}
        description="Production checks which rows can still go back before anything changes."
        footer={
          <>
            <Button variant="ghost" onClick={onClose}>
              Close
            </Button>
            {preview && (options.full || options.partial) ? (
              <Button variant="primary" disabled={choice === null} onClick={controller.open}>
                {choice === "partial" ? `Undo the other ${undoable.toLocaleString("en-GB")} rows` : `${verb} ${action.label}`}
              </Button>
            ) : null}
          </>
        }
      >
        {result.isError ? (
          <div role="alert" className="flex flex-col items-start gap-3">
            <p className="m-0 text-body-sm text-on-surface">{releaseErrorText(result.error)}</p>
            <Button variant="secondary" size="sm" disabled={wait > 0} loading={result.isFetching} onClick={() => void result.refetch()}>
              {wait > 0 ? `Try again in ${wait}s` : "Try again"}
            </Button>
          </div>
        ) : !preview ? (
          <p className="m-0 text-body-sm text-on-surface-variant" role="status">
            Checking which rows can go back…
          </p>
        ) : (
          <div className="flex flex-col gap-3">
            <p className="m-0 text-body-sm text-on-surface">
              <span className="font-mono font-bold tabular-nums">{undoable.toLocaleString("en-GB")}</span> {undoable === 1 ? "row goes" : "rows go"} back.
              {shown.counts.blocked > 0 ? (
                <>
                  {" "}
                  <span className="font-mono font-bold tabular-nums">{shown.counts.blocked.toLocaleString("en-GB")}</span> {shown.counts.blocked === 1 ? "row can’t" : "rows can’t"}:
                </>
              ) : null}
            </p>
            {shown.blocked.length > 0 ? (
              <ul aria-label="Rows that can’t go back" className="m-0 flex max-h-64 list-none flex-col gap-1 overflow-y-auto p-0">
                {named.map((row, index) => (
                  <li key={`${shown.blocked[index]?.keyId} ${index}`} className="text-body-sm text-on-surface">
                    <span className="font-semibold">{DATASET_LABEL[row.dataset]}</span> <span className="font-mono">{row.key}</span>: {blockedWhy(row)}
                  </li>
                ))}
              </ul>
            ) : null}
            {options.partial ? (
              <>
                <p className="m-0 text-body-sm text-on-surface-variant">The whole release can’t go back while these rows are blocked.</p>
                <Checkbox
                  label={`Undo the other ${undoable.toLocaleString("en-GB")} rows and keep these as they are`}
                  checked={choice === "partial"}
                  onChange={(event) => setPicked({ sha: shown.previewSha256, choice: event.currentTarget.checked ? "partial" : null })}
                />
              </>
            ) : null}
            {!options.full && !options.partial ? (
              <p className="m-0 text-body-sm text-on-surface">{undoable === 0 && shown.counts.blocked === 0 ? "Nothing in this release can go back." : "Every row is blocked, so nothing can go back."}</p>
            ) : null}
          </div>
        )}
      </Modal>
      {preview ? <ConfirmFlow controller={controller} copy={confirmCopy(subject)} adminName={adminName} /> : null}
    </>
  )
}
