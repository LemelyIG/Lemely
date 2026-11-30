/* Hallmark · pre-emit critique: P4 H3 E4 S3 R4 V3 */
import { useQueryClient } from "@tanstack/react-query"
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet"
import { paperResultKey } from "@/lib/hooks/usePaperResultApi"
import { SelfReviewPanel } from "@/portals/student/components/SelfReviewPanel"

/* Keep-list K18: the self-review panel, unchanged, opened from the row. Closing it refreshes the result,
   because a granted self-mark moves the marks. Where focus lands is the owner's call: the row may be gone. */
export function SelfReviewSheet({
  open,
  attemptId,
  questionResultId,
  title,
  onClose,
  onReturnFocus,
}: {
  open: boolean
  attemptId: string
  questionResultId: string
  title: string
  onClose: () => void
  onReturnFocus: () => void
}) {
  const queryClient = useQueryClient()
  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          void queryClient.invalidateQueries({ queryKey: paperResultKey(attemptId) })
          onClose()
        }
      }}
    >
      <SheetContent
        side="adaptive"
        nativeBodyClassName="grid gap-3 p-5"
        aria-describedby={undefined}
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          onReturnFocus()
        }}
      >
        <SheetTitle className="s1-sheet-title">{title}</SheetTitle>
        <SelfReviewPanel attemptId={attemptId} questionResultId={questionResultId} />
      </SheetContent>
    </Sheet>
  )
}
