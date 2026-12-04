/* Hallmark · pre-emit critique: P4 H4 E4 S5 R4 V4 */
import { useState } from "react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardBody } from "@/components/ui/card"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { Modal } from "@/components/ui/modal"
import { ListSkeleton, PageHeaderSkeleton } from "@/components/ui/loading-shapes"
import { Eyebrow } from "@/components/ui/primitives"
import { QueryState } from "@/components/ui/query-state"
import { EmptyState } from "@/components/ui/state-views"
import { activeEnv, type AdminEnv } from "@/lib/adminEnv"
import { adminLoadFailureMessage, isRetryRefusal, retryMarkingFailureMessage } from "@/lib/adminOutcome"
import type { MarkingAttentionItem } from "@/lib/adminTypes"
import { useMarkingAttention, useRetryMarking } from "@/lib/hooks/useAdminApi"

/**
 * Platform · Marking that needs a person.
 *
 * Reads `GET /api/admin/quiz-submissions/attention`; writes through
 * `POST /api/admin/quiz-submissions/{id}/retry-marking`, which queues one paid marking run and
 * answers 202 before it starts. The server decides whether a retry may start (a live run is never
 * taken over), so this screen only keeps a second click from being sent while one is in flight.
 *
 * **The environment is fixed when the dialog opens.** The confirmation shows which backend it
 * will charge (the modal's environment pill), and the request is bound to that same environment,
 * so switching the console's environment while the dialog is open cannot move the run elsewhere.
 *
 * **Queued is local, and short-lived.** After a 202 the row says "Queued" until the list is read
 * again; from then the server's own `state` ("Marking now") takes over. If that read shows the
 * row needing a retry again, the run already ended and the button comes back.
 */
export function MarkingRetries() {
  const query = useMarkingAttention()
  const retry = useRetryMarking()
  const [confirming, setConfirming] = useState<{ item: MarkingAttentionItem; env?: AdminEnv } | null>(null)
  const [queuedAt, setQueuedAt] = useState<ReadonlyMap<string, number>>(new Map())

  const queued = new Set(
    [...queuedAt].filter(([, at]) => query.dataUpdatedAt <= at).map(([submissionId]) => submissionId),
  )

  const close = () => {
    retry.reset()
    setConfirming(null)
  }

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-col gap-1.5">
        <Eyebrow>Platform admin</Eyebrow>
        <h1 className="text-display-lg text-on-surface">Marking</h1>
        <p className="max-w-prose text-body-md text-on-surface-variant">
          Submitted quizzes whose marking stopped or never finished. No marks were saved for these,
          so the student is still waiting on a result.
        </p>
      </header>

      <QueryState
        query={query}
        skeleton={
          <>
            <PageHeaderSkeleton />
            <ListSkeleton rows={3} />
          </>
        }
        error={{ heading: "We couldn't load marking", body: adminLoadFailureMessage }}
        isEmpty={(data) => data.items.length === 0}
        empty={
          <EmptyState
            marginalia="all marked"
            heading="Nothing needs a retry"
            body="Every submitted quiz is marked or being marked now. A quiz appears here when its marking stops with an error or does not finish."
          />
        }
      >
        {(data) => (
          <AttentionList
            items={data.items}
            queued={queued}
            onRetry={(item) => setConfirming({ item, env: activeEnv() ?? undefined })}
          />
        )}
      </QueryState>

      {confirming ? (
        <RetryConfirmDialog
          item={confirming.item}
          env={confirming.env}
          pending={retry.isPending}
          error={retry.isError && !isRetryRefusal(retry.error) ? retryMarkingFailureMessage(retry.error) : null}
          refusal={retry.isError && isRetryRefusal(retry.error) ? retryMarkingFailureMessage(retry.error) : null}
          onCancel={close}
          onConfirm={() =>
            retry.mutate(
              { submissionId: confirming.item.submissionId, env: confirming.env },
              {
                onSuccess: () => {
                  setQueuedAt((previous) => new Map(previous).set(confirming.item.submissionId, Date.now()))
                  close()
                },
              },
            )
          }
        />
      ) : null}
    </div>
  )
}

/** When a time is worth reading to the minute: the gap between submit and the last try matters. */
function formatMarkingTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  })
}

function Stamp({ label, iso, missing }: { label: string; iso: string | null; missing: string }) {
  return (
    <span className="text-body-sm text-on-surface-variant">
      {label}{" "}
      {iso ? (
        <time dateTime={iso} className="font-mono tabular-nums text-on-surface">
          {formatMarkingTime(iso)}
        </time>
      ) : (
        <span className="text-on-surface">{missing}</span>
      )}
    </span>
  )
}

/**
 * The rows. Presentational, so the list's states (needs a retry, queued, marking now) can be
 * rendered and checked without a query client.
 */
export function AttentionList({
  items,
  queued,
  onRetry,
}: {
  items: MarkingAttentionItem[]
  queued: ReadonlySet<string>
  onRetry: (item: MarkingAttentionItem) => void
}) {
  return (
    <div className="flex flex-col gap-3">
      {items.map((item) => {
        const running = item.state === "marking"
        const isQueued = !running && queued.has(item.submissionId)
        return (
          <Card key={item.submissionId}>
            <CardBody className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex min-w-0 flex-col gap-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-body-md text-on-surface">{item.studentName}</span>
                  {running ? <Badge tone="info">Marking now</Badge> : null}
                  {isQueued ? <Badge tone="info">Queued</Badge> : null}
                </div>
                <span className="text-body-sm text-on-surface-variant">{item.quizTitle}</span>
                <span className="text-body-sm text-on-surface">{item.problem}</span>
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  <Stamp label="Submitted" iso={item.submittedAt} missing="unknown" />
                  <Stamp label="Last tried" iso={item.lastAttemptAt} missing="Not tried yet" />
                </div>
              </div>
              <div className="flex flex-none">
                <Button variant="primary" disabled={running || isQueued} onClick={() => onRetry(item)}>
                  Retry marking
                </Button>
              </div>
            </CardBody>
          </Card>
        )
      })}
    </div>
  )
}

/**
 * The confirmation. Not destructive (nothing is removed and the student loses nothing), but it
 * spends money, so it says so and cannot be answered by Escape or a scrim tap.
 *
 * A refusal (already marked, still running, not submitted) is final for now: pressing again would
 * only be refused again, so the dialog gives the server's plain reason and offers Close alone. Any
 * other failure (`error`) keeps Retry, since nothing was charged and a second press may work.
 */
export function RetryConfirmDialog({
  item,
  pending,
  error,
  refusal,
  env,
  onConfirm,
  onCancel,
}: {
  item: MarkingAttentionItem
  /** The backend fixed when the dialog opened; its pill names it, and the request goes there. */
  env?: AdminEnv
  pending: boolean
  error: string | null
  refusal: string | null
  onConfirm: () => void
  onCancel: () => void
}) {
  if (refusal) {
    return (
      <Modal
        open
        onClose={onCancel}
        title="Marking was not retried"
        description={`${item.studentName}, ${item.quizTitle}.`}
        size="sm"
        env={env}
        hideCloseButton
        footer={
          <div data-primary-first className="flex justify-end">
            <Button variant="primary" onClick={onCancel}>
              Close
            </Button>
          </div>
        }
      >
        <p role="status" className="text-body-md text-on-surface">
          {refusal} Nothing was charged.
        </p>
      </Modal>
    )
  }
  return (
    <ConfirmModal
      open
      title="Retry marking?"
      description={`${item.studentName}, ${item.quizTitle}.`}
      consequence="This uses one paid marking run. The student sees their result as soon as it finishes."
      destructive={false}
      confirmLabel="Retry marking"
      pendingLabel="Queuing…"
      cancelLabel="Go back"
      pending={pending}
      error={error}
      env={env}
      onConfirm={onConfirm}
      onCancel={onCancel}
    />
  )
}
