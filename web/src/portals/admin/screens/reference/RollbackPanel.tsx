/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useToast } from "@/components/ui/toast"
import { activeEnv } from "@/lib/adminEnv"
import { type Changeset } from "@/lib/adminReference"
import { ArmButton } from "./ArmButton"
import { newRequestId, nextRequestId, outcomeOf, rollbackIn, rollbackProblem, type Problem, type RollbackRow } from "./draftModel"
import { keyLabel } from "./referenceModel"

/** Why a rollback did not happen. A refusal the server checked offers no retry. */
export function RollbackProblemView({ problem, onRetry }: { problem: Problem & { rows: RollbackRow[] }; onRetry: () => void }) {
  return (
    <div role="alert" className="flex flex-col gap-2 rounded-inner bg-error-container p-3.5 text-body-sm text-on-error-container">
      <p className="m-0 font-semibold">{problem.message}</p>
      {problem.issues.length + problem.rows.length > 0 ? (
        <ul className="m-0 flex list-disc flex-col gap-1 ps-5">
          {problem.issues.map((issue) => (
            <li key={issue}>{issue}</li>
          ))}
          {problem.rows.map((row) => (
            <li key={`${row.dataset} ${row.keyId}`}>{keyLabel(row.key)}</li>
          ))}
        </ul>
      ) : null}
      {problem.retry ? (
        <Button size="sm" className="self-start" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  )
}

/** Rolls one release back in staging, on a second press. */
export function RollbackPanel({ changeset, onDone }: { changeset: Changeset; onDone: () => void }) {
  const client = useQueryClient()
  const { toast } = useToast()
  const [env] = useState(activeEnv)
  const [reason, setReason] = useState("")
  // Made once, and kept while an attempt got no answer: the server then
  // answers a retry with the rollback it already made.
  const [requestId, setRequestId] = useState(newRequestId)
  const mutation = useMutation({
    mutationFn: () => rollbackIn(env, changeset.id, { requestId, reason: reason.trim() || undefined }),
    onError: (err) => setRequestId((id) => nextRequestId(id, err)),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["admin", "reference"] })
      toast({ title: "Rolled back in staging", description: "Staging is as it was before this change. Nothing reached students." })
      onDone()
    },
  })
  const uncertain = mutation.isError && outcomeOf(mutation.error) === "uncertain"
  // The server checked and said no: pressing again would get the same answer.
  const refused = mutation.isError && !uncertain
  return (
    <div className="flex flex-col gap-3">
      {mutation.isError ? <RollbackProblemView problem={rollbackProblem(mutation.error)} onRetry={() => mutation.mutate()} /> : null}
      {refused ? null : (
        <>
          <Input label="Note for the history (optional)" value={reason} maxLength={500} disabled={mutation.isPending || uncertain} onChange={(event) => setReason(event.target.value)} />
          <ArmButton
            className="self-start"
            label="Roll back this change"
            armedLabel="Click again to roll back"
            loading={mutation.isPending}
            disabled={uncertain}
            onConfirm={() => mutation.mutate()}
          />
        </>
      )}
    </div>
  )
}
