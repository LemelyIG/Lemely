/* Hallmark · pre-emit critique: P4 H4 E4 S4 R5 V3 */
import { ConfirmModal } from "@/components/ui/confirm-modal"

/* Mock #confirm: friction before challenging a mark Lemely was confident about. Reuses the kit's confirm.
   Neither answer is destructive, so the confirm reads in the primary role and the safe choice names what it keeps.
   For the same reason it is dismissible: Escape, a scrim tap and browser back are "Keep my mark", as in the mock,
   and focus returns to the button that opened it. */
export function ChallengeConfirm({
  open,
  title,
  body,
  onKeep,
  onSure,
}: {
  open: boolean
  title: string
  body: string
  onKeep: () => void
  onSure: () => void
}) {
  return (
    <ConfirmModal
      open={open}
      title={title}
      consequence={body}
      destructive={false}
      dismissible
      confirmLabel="Yes, challenge"
      cancelLabel="Keep my mark"
      onConfirm={onSure}
      onCancel={onKeep}
    />
  )
}
