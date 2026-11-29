/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useState } from "react"
import { useNavigate } from "react-router-dom"
import { Trash } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { ApiError } from "@/lib/api"
import { useDeletePaper } from "@/lib/hooks/usePaperDeletionApi"
import { deletionRefusal, isDeletionRefusal } from "@/lib/paperDeletion"
import { studentLoadFailureMessage } from "@/lib/studentOutcome"

/* Moved from the old PaperResult.tsx (spec 2026-09-22, Task 14). Same for every paper: no
   pre-signalling, no disabled state. The refusal is discovered on the request. */
export function DeletePaperControl({ attemptId, subjectCode }: { attemptId: string; subjectCode: string }) {
  const navigate = useNavigate()
  const deletePaper = useDeletePaper()
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleConfirm() {
    setError(null)
    try {
      await deletePaper.mutateAsync({ attemptId })
      navigate(`/student/subject/${subjectCode}`)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && isDeletionRefusal(err.body)) {
        setError(deletionRefusal(err.body))
      } else if (err instanceof ApiError && err.status === 404) {
        setError("This paper isn't here anymore.")
      } else {
        setError(studentLoadFailureMessage(err))
      }
    }
  }

  return (
    <>
      <Button
        variant="ghost"
        size="sm"
        data-print="hide"
        className="justify-self-start text-on-surface-variant"
        onClick={() => {
          setError(null)
          setOpen(true)
        }}
      >
        <Trash size={16} weight="bold" />
        Delete this paper
      </Button>
      <ConfirmModal
        open={open}
        title="Delete this paper?"
        consequence="It moves to Recently deleted, where you can restore it for a while."
        confirmLabel="Delete"
        pendingLabel="Deleting…"
        pending={deletePaper.isPending}
        error={error}
        onConfirm={handleConfirm}
        onCancel={() => {
          setOpen(false)
          setError(null)
        }}
      />
    </>
  )
}
