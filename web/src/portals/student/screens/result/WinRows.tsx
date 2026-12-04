/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useEffect, useReducer, useRef } from "react"
import { useNavigate } from "react-router-dom"
import { useQueryClient } from "@tanstack/react-query"
import { HairRows } from "@/components/redesign"
import { Button } from "@/components/ui/button"
import { useToast } from "@/components/ui/toast"
import { reportClientError } from "@/lib/clientErrors"
import { fetchFreshResult, paperResultKey, useSendChallenge } from "@/lib/hooks/usePaperResultApi"
import type { PaperResult } from "@/lib/paperResultTypes"
import { ChallengeConfirm } from "./ChallengeConfirm"
import { ChallengeSheet } from "./ChallengeSheet"
import { SelfReviewSheet } from "./SelfReviewSheet"
import { WinRow } from "./WinRow"
import {
  INITIAL_FLOW,
  flowHandlers,
  flowReducer,
  focusTarget,
  pruneEvent,
  releaseSettled,
  retryChallenge,
  sheetPending,
  submitChallenge,
  type FlowHandlers,
  type FlowState,
  type SubmitDeps,
} from "./challengeFlow"
import { confirmCopy, lostTotal, sheetSubtitle, visibleRows, type WinRow as Row } from "./resultModel"

export interface WinRowsViewProps extends FlowHandlers {
  result: PaperResult
  rows: Row[]
  shown: Row[]
  hasMore: boolean
  flow: FlowState
  pending: boolean
  onExpand: () => void
  onReturnFocus: () => void
}

/* The section as the flow state describes it. A plain function: every dialog is looked up in the live rows
   by id, so a row the server has since changed or removed cannot leave a stale dialog behind. */
export function WinRowsView({
  result, rows, shown, hasMore, flow, pending,
  onExpand, onToggle, onChallenge, onPractise, onSelfReview, onKeep, onSure, onCancel, onSend, onRetry, onSelfReviewClose, onReturnFocus,
}: WinRowsViewProps) {
  const byId = (id: string | null) => (id === null ? null : (rows.find((row) => row.id === id) ?? null))
  const confirmRow = byId(flow.confirmId)
  const sheetRow = byId(flow.sheetId)
  const sheetAction = sheetRow && sheetRow.action.kind === "challenge" ? sheetRow.action : null
  const selfReviewRow = byId(flow.selfReviewId)
  const held = sheetRow ? (flow.unresolved[sheetRow.id] ?? null) : null
  return (
    <section aria-labelledby="s1-win">
      <h2 id="s1-win" tabIndex={-1} className="s1-sec text-on-surface">
        {result.viewer === "student" ? "Marks you can win" : "Where the marks were lost"}
      </h2>
      <p className="mt-0.5 text-body-md text-on-surface-variant">
        <span className="font-mono">{lostTotal(result)}</span> marks to win back. Biggest answers first.
      </p>
      <div className="mt-3">
        <HairRows aria-label="Answers with marks to win">
          {shown.map((row) => (
            <WinRow
              key={row.id}
              row={row}
              attemptId={result.attemptId}
              viewer={result.viewer}
              open={flow.openId === row.id}
              onToggle={() => onToggle(row.id)}
              onChallenge={(button) => onChallenge(row.id, button)}
              onPractise={() => {
                if (row.practiceHref) onPractise(row.practiceHref)
              }}
              onSelfReview={(button) => onSelfReview(row.id, button)}
            />
          ))}
        </HairRows>
        {hasMore ? (
          <Button variant="secondary" className="s1-tonal mt-2.5 w-full" onClick={onExpand}>
            Show all answers
          </Button>
        ) : null}
      </div>

      {confirmRow ? <ChallengeConfirm open {...confirmCopy(confirmRow, result)} onKeep={onKeep} onSure={onSure} /> : null}
      {sheetRow && sheetAction ? (
        <ChallengeSheet
          key={sheetRow.id}
          open
          title={sheetRow.title}
          subtitle={sheetSubtitle(result)}
          minChars={sheetAction.minChars}
          needsTick={sheetAction.needsTick}
          pending={pending}
          error={flow.error}
          unresolved={held !== null}
          draft={held ? { reason: held.reason, ticked: held.ticked } : null}
          onCancel={onCancel}
          onSend={(reason, ticked) => onSend(sheetRow.id, reason, ticked)}
          onRetry={() => onRetry(sheetRow.id)}
          onReturnFocus={onReturnFocus}
        />
      ) : null}
      {selfReviewRow ? (
        <SelfReviewSheet
          open
          attemptId={result.attemptId}
          questionResultId={selfReviewRow.id}
          title={selfReviewRow.title}
          onClose={onSelfReviewClose}
          onReturnFocus={onReturnFocus}
        />
      ) : null}
    </section>
  )
}

/* "Marks you can win". Owns the open row, the confirm, the challenge sheet and the self-review sheet through
   one reducer (`challengeFlow.ts`), and wires them to the router, the toast and the mutation. The result and
   its rows come from the page, which keeps the cached result on screen if a refresh fails. */
export function WinRows({
  result,
  rows,
  expanded,
  onExpand,
}: {
  result: PaperResult
  rows: Row[]
  expanded: boolean
  onExpand: () => void
}) {
  const navigate = useNavigate()
  const { toast } = useToast()
  const queryClient = useQueryClient()
  const send = useSendChallenge()
  const [flow, dispatch] = useReducer(flowReducer, INITIAL_FLOW)
  const trigger = useRef<HTMLButtonElement | null>(null)
  const guard = useRef(false)
  const held = useRef<Set<string>>(new Set())
  // The close-autofocus handler is captured by a sheet that is gone by the time it runs: read the latest.
  const focusDest = useRef(flow.focus)
  focusDest.current = flow.focus
  const { shown, hasMore } = visibleRows(rows, expanded)

  useEffect(() => {
    releaseSettled(held.current, rows)
    dispatch(pruneEvent(rows))
  }, [rows])

  const deps: SubmitDeps = {
    attemptId: result.attemptId,
    reviewerName: result.reviewer?.teacherName ?? null,
    send: send.mutateAsync,
    dispatch,
    invalidate: () => void queryClient.invalidateQueries({ queryKey: paperResultKey(result.attemptId) }),
    reconcile: () => fetchFreshResult(queryClient, result.attemptId),
    toast: (title) => void toast({ title }),
    guard,
    held,
  }

  function returnFocus() {
    const target = focusTarget<HTMLElement>(focusDest.current, {
      trigger: trigger.current,
      row: (id) => document.querySelector<HTMLElement>(`[data-row-toggle="${CSS.escape(id)}"]`),
      heading: () => document.getElementById("s1-win"),
    })
    target?.focus()
  }

  // A throw after the send went is ours, not a failed send: report it and refresh so the screen tells the truth.
  function onFault(error: unknown) {
    reportClientError({ error, kind: "rejection" })
    deps.invalidate()
  }

  const handlers = flowHandlers({
    rows,
    dispatch,
    trigger,
    navigate,
    send: (rowId, reason, ticked) => void submitChallenge(deps, rowId, reason, ticked).catch(onFault),
    retry: (held) => void retryChallenge(deps, held).catch(onFault),
    unresolved: flow.unresolved,
  })

  return (
    <WinRowsView
      result={result}
      rows={rows}
      shown={shown}
      hasMore={hasMore}
      flow={flow}
      pending={sheetPending(flow, send.isPending)}
      onExpand={onExpand}
      onReturnFocus={returnFocus}
      {...handlers}
    />
  )
}
