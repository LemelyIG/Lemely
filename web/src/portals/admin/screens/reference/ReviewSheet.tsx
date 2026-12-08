/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Chip } from "@/components/ui/chip"
import { Input } from "@/components/ui/input"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { EmptyState } from "@/components/ui/state-views"
import { useToast } from "@/components/ui/toast"
import { activeEnv } from "@/lib/adminEnv"
import { adminLoadFailureMessage, adminMutationFailureMessage } from "@/lib/adminOutcome"
import { listDrafts, referenceErrorCode, type DraftListing } from "@/lib/adminReference"
import { ArmButton } from "./ArmButton"
import { ChangeFields } from "./ChangesetSheet"
import { discardIn, initialSelection, newRequestId, nextRequestId, NO_ANSWER, outcomeOf, publishIn, publishProblem, publishRefs, selectable, settlePublish, showsPublishControls, unansweredPublish, type PublishBody } from "./draftModel"
import { changedFields, DATASET_LABEL, isDataset, keyLabel } from "./referenceModel"
import { SheetFrame } from "./SheetFrame"

const DRAFTS_KEY = ["admin", "reference", "drafts"] as const

function kindOf(draft: DraftListing): { label: string; tone: "ok" | "err" | "info" } {
  if (draft.op === "delete") return { label: "Removal", tone: "err" }
  return draft.live === null ? { label: "New row", tone: "ok" } : { label: "Change", tone: "info" }
}

interface DraftListProps {
  drafts: readonly DraftListing[]
  selected: ReadonlySet<string>
  /** Held still while a publish waits for an answer. */
  frozen: boolean
  onToggle: (id: string) => void
  onDiscard: (draft: DraftListing) => void
  discarding: string | null
}

/** The drafts waiting in staging. One made against an older row can't be picked. */
export function DraftList({ drafts, selected, frozen, onToggle, onDiscard, discarding }: DraftListProps) {
  return (
    <ul className="m-0 flex list-none flex-col gap-3 p-0">
      {drafts.map((draft) => {
        const name = keyLabel(draft.key)
        const kind = kindOf(draft)
        const fields = changedFields({ dataset: draft.dataset, key: draft.key, before: draft.live, after: draft.op === "delete" || draft.payload === null ? null : { row: draft.payload, owner: null } })
        return (
          <li key={draft.id} className="flex gap-3 rounded-inner bg-surface-container p-3.5">
            <Checkbox
              aria-label={`Include ${name}`}
              className="mt-0.5"
              checked={selectable(draft) && selected.has(draft.id)}
              disabled={!selectable(draft) || frozen}
              onChange={() => onToggle(draft.id)}
            />
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="m-0 font-mono text-dense-lg font-bold tabular-nums text-on-surface">{name}</h3>
                <Chip tone={kind.tone}>{kind.label}</Chip>
                {draft.stale ? <Chip tone="warn">Out of date</Chip> : null}
                <span className="ms-auto text-dense-sm text-on-surface-variant">{isDataset(draft.dataset) ? DATASET_LABEL[draft.dataset] : null}</span>
              </div>
              {draft.stale ? (
                <p className="m-0 mt-1.5 text-dense-sm text-on-surface-variant">The row changed in staging after this draft was made. Discard it and make it again.</p>
              ) : null}
              <ChangeFields fields={fields} />
              <ArmButton
                variant="ghost"
                size="sm"
                className="-ms-2 mt-2"
                label={<>Discard<span className="sr-only"> the draft for {name}</span></>}
                armedLabel={`Click again to discard the draft for ${name}`}
                armKey={`${draft.id} ${draft.revision}`}
                loading={discarding === draft.id}
                disabled={frozen || (discarding !== null && discarding !== draft.id)}
                onConfirm={() => onDiscard(draft)}
              />
            </div>
          </li>
        )
      })}
    </ul>
  )
}

/**
 * Review and publish staging's drafts. The request id is made when the review
 * opens and kept while an attempt got no answer, so a retry can't publish twice.
 * An attempt with no answer outlives the sheet: reopening it offers the same retry.
 */
export function ReviewSheet({ onClose }: { onClose: () => void }) {
  const client = useQueryClient()
  const { toast } = useToast()
  const [env] = useState(activeEnv)
  const drafts = useQuery({ queryKey: DRAFTS_KEY, queryFn: ({ signal }) => listDrafts(1, { signal }) })
  // Read once: while this sheet is open, the mutation below owns the attempt.
  const [earlier] = useState(() => unansweredPublish(client))
  const [picked, setPicked] = useState<Set<string> | null>(() => (earlier ? new Set(earlier.drafts.map(({ id }) => id)) : null))
  const [reason, setReason] = useState(earlier?.reason ?? "")
  // A retry of the earlier attempt resends its own body and id; this one is for a new publish.
  const [requestId, setRequestId] = useState(newRequestId)
  const [discardError, setDiscardError] = useState<string | null>(null)
  // The discarded row's button is gone, so focus lands on what happened instead of the page.
  const [discarded, setDiscarded] = useState(false)
  const outcome = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (discarded || discardError) outcome.current?.focus()
  }, [discarded, discardError])
  const rows = drafts.data?.rows ?? []
  const selected = picked ?? initialSelection(rows)
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["admin", "reference"] })
  }

  const publish = useMutation({
    mutationFn: (body: PublishBody) => publishIn(env, body),
    onSettled: (_changeset, err, body) => settlePublish(client, body, err),
    onError: (err) => {
      setRequestId((id) => nextRequestId(id, err))
      if (outcomeOf(err) === "refused") {
        const { staleIds } = publishProblem(err)
        if (staleIds.length > 0) setPicked(new Set([...selected].filter((id) => !staleIds.includes(id))))
        void drafts.refetch()
      }
    },
    onSuccess: (_changeset, body) => {
      refresh()
      toast({ title: `Published ${body.drafts.length === 1 ? "1 change" : `${body.drafts.length} changes`} to staging`, description: "It's in the history if it needs rolling back." })
      onClose()
    },
  })
  const discard = useMutation({
    mutationFn: (draft: DraftListing) => discardIn(env, draft),
    onMutate: () => {
      setDiscardError(null)
      setDiscarded(false)
    },
    onSuccess: (_done, draft) => {
      setPicked(new Set([...selected].filter((id) => id !== draft.id)))
      setDiscarded(true)
      refresh()
    },
    onError: (err) => {
      const code = referenceErrorCode(err)
      setDiscardError(
        outcomeOf(err) === "moved"
          ? publishProblem(err).message
          : code === "draft_changed" || code === "not_found"
            ? "That draft changed or was already discarded. The list is up to date now."
            : adminMutationFailureMessage(err),
      )
      void drafts.refetch()
    },
  })

  // The last attempt, from this sheet or from before it was closed, and whether its answer is still unknown.
  const attempt = publish.variables ?? (publish.isIdle ? earlier : null)
  const uncertain = (publish.isError && outcomeOf(publish.error) === "uncertain") || (publish.isIdle && earlier !== null)
  const frozen = publish.isPending || uncertain
  const refs = publishRefs(rows, selected)
  const problem = publish.isError ? publishProblem(publish.error) : uncertain ? { message: NO_ANSWER, issues: [] as string[] } : null
  const count = refs.length === 1 ? "1 change" : `${refs.length} changes`

  return (
    <SheetFrame
      open
      onClose={() => !publish.isPending && onClose()}
      closeLabel="Close the review"
      title="Review changes"
      description="Pick the drafts to publish to staging. Production doesn't change."
      footer={
        showsPublishControls({ loaded: drafts.data !== undefined, drafts: rows.length, uncertain }) ? (
          <>
            {problem ? (
              <div role="alert" className="flex flex-col gap-2 rounded-inner bg-error-container p-3.5 text-body-sm text-on-error-container">
                <p className="m-0 font-semibold">{problem.message}</p>
                {problem.issues.length > 0 ? (
                  <ul className="m-0 flex list-disc flex-col gap-1 ps-5">
                    {problem.issues.map((issue) => (
                      <li key={issue}>{issue}</li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}
            <Input label="Note for the history (optional)" value={reason} maxLength={500} disabled={frozen} onChange={(event) => setReason(event.target.value)} />
            {uncertain && attempt ? (
              // The same request again: the server answers with what it already did, if it did.
              <Button variant="primary" className="self-start" onClick={() => publish.mutate(attempt)}>
                Try again
              </Button>
            ) : (
              <ArmButton
                variant="primary"
                className="self-start"
                label={refs.length === 0 ? "Pick a draft to publish" : `Publish ${count} to staging`}
                armedLabel={`Click again to publish ${count}`}
                armKey={refs.map(({ id, revision }) => `${id}:${revision}`).join(",")}
                loading={publish.isPending}
                disabled={refs.length === 0 || discard.isPending}
                onConfirm={() => publish.mutate({ requestId, drafts: refs, ...(reason.trim() ? { reason: reason.trim() } : {}) })}
              />
            )}
          </>
        ) : undefined
      }
    >
      <QueryState
        query={drafts}
        skeleton={<ListSkeleton rows={3} />}
        error={{ heading: "We couldn't load the drafts", body: adminLoadFailureMessage, compact: true }}
        isEmpty={(data) => data.rows.length === 0}
        empty={<EmptyState compact kicker={null} heading="Nothing waiting for review" body="Edits, imports and uploads in staging wait here until they're published." />}
      >
        {(data) => (
          <div className="flex flex-col gap-3">
            {discardError ? (
              <p ref={outcome} tabIndex={-1} role="alert" className="m-0 rounded-inner bg-error-container p-3 text-body-sm text-on-error-container focus-visible:outline-2 focus-visible:outline-primary">
                {discardError}
              </p>
            ) : discarded ? (
              <p ref={outcome} tabIndex={-1} role="status" className="m-0 text-body-sm text-on-surface-variant focus-visible:outline-2 focus-visible:outline-primary">
                Draft discarded.
              </p>
            ) : null}
            {data.total > data.rows.length ? (
              <p className="m-0 text-body-sm text-on-surface-variant">
                Showing {data.rows.length} of {data.total} drafts in publish order. Review this batch first.
              </p>
            ) : null}
            <DraftList
              drafts={data.rows}
              selected={selected}
              frozen={frozen}
              discarding={discard.isPending ? (discard.variables?.id ?? null) : null}
              onDiscard={(draft) => discard.mutate(draft)}
              onToggle={(id) => {
                const next = new Set(selected)
                if (!next.delete(id)) next.add(id)
                setPicked(next)
              }}
            />
          </div>
        )}
      </QueryState>
    </SheetFrame>
  )
}
