/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { useMutation } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { useToast } from "@/components/ui/toast"
import type { AdminEnv } from "@/lib/adminEnv"
import { adminMutationFailureMessage } from "@/lib/adminOutcome"
import { REASON_MAX_CHARS, type Finding } from "@/lib/adminReference"
import { reasonProblem } from "./anomalyModel"
import { ackFailure, markExpected, undoExpected } from "./draftModel"

export interface ExpectFormProps {
  env: AdminEnv
  finding: Finding
  /** Reads the list again after a change, or after the server says the finding moved. */
  onChanged: () => void
  onDone: () => void
}

/**
 * Asks why a finding is expected and marks it so, with Undo in the toast.
 * Loaded only where writing is allowed; the reason survives a refetch
 * because the row stays mounted while the list is read again.
 */
export function ExpectForm({ env, finding, onChanged, onDone }: ExpectFormProps) {
  const { toast } = useToast()
  const [reason, setReason] = useState("")
  const [problem, setProblem] = useState<string | null>(null)

  const undo = (ackId: string) =>
    undoExpected(env, ackId).then(
      () => {
        toast({ title: "Back on the list", description: "Future scans report it again." })
        onChanged()
      },
      (err: unknown) => toast({ variant: "error", title: "Nothing changed", description: adminMutationFailureMessage(err) }),
    )

  const mark = useMutation({
    mutationFn: (text: string) => markExpected(env, finding, text),
    onSuccess: (ack) => {
      toast({
        title: "Marked as expected",
        description: "Future scans skip it until it changes.",
        action: { label: "Undo", onClick: () => void undo(ack.id) },
      })
      onChanged()
      onDone()
    },
    onError: (err) => {
      const { refetch, message } = ackFailure(err)
      toast({ variant: "error", title: "Nothing changed", description: message })
      if (refetch) onChanged()
    },
  })

  return (
    <form
      className="mt-3 flex max-w-prose flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        const found = reasonProblem(reason)
        setProblem(found)
        if (found === null && !mark.isPending) mark.mutate(reason)
      }}
    >
      <Textarea
        label="Why is this expected?"
        hint="Future scans skip it until it changes."
        value={reason}
        maxLength={REASON_MAX_CHARS}
        rows={2}
        error={problem ?? undefined}
        onChange={(event) => setReason(event.target.value)}
      />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" size="sm" loading={mark.isPending}>
          Mark expected
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={mark.isPending} onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

/**
 * Puts a finding marked expected back on the list. Lives here with the other
 * anomaly write so the list stays read-only until a writable staging loads it.
 */
export function UndoExpected({ env, ackId, onChanged }: { env: AdminEnv; ackId: string; onChanged: () => void }) {
  const { toast } = useToast()
  const undo = useMutation({
    mutationFn: () => undoExpected(env, ackId),
    onSuccess: () => {
      toast({ title: "Back on the list", description: "Future scans report it again." })
      onChanged()
    },
    onError: (err) => toast({ variant: "error", title: "Nothing changed", description: ackFailure(err).message }),
  })
  return (
    <Button variant="ghost" size="sm" loading={undo.isPending} onClick={() => undo.mutate()}>
      Undo
    </Button>
  )
}
