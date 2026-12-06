/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { KeyboardEvent } from "react"
import {
  ArrowCounterClockwise,
  Database,
  LockSimple,
  SealCheck,
  UsersThree,
  Warning,
  type Icon,
} from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Modal } from "@/components/ui/modal"
import { READ_LOCK_MS } from "./confirmMachine"
import type { ConfirmCopy, LineIcon } from "./confirmCopy"
import "./confirm.css"

/*
 * What a production write does, read before it can be confirmed. The confirm
 * button stays locked for 3 s of visible time; its fill shows the lock running
 * out and is decorative (numbers carry it, and reduced motion keeps only them).
 * Focus starts on Cancel.
 */

const ICONS: Record<LineIcon, Icon> = {
  data: Database,
  students: UsersThree,
  marked: SealCheck,
  undo: ArrowCounterClockwise,
  drift: Warning,
  kept: LockSimple,
}

/** A held key repeats keydown; a repeat is never a decision. */
export function ignoreRepeat(event: Pick<KeyboardEvent, "repeat" | "preventDefault">): void {
  if (event.repeat) event.preventDefault()
}

interface CountdownConfirmDialogProps {
  open: boolean
  copy: ConfirmCopy
  /** Visible reading time still to go; 0 unlocks the confirm button. */
  msLeft: number
  onConfirm(): void
  onCancel(): void
}

export function CountdownConfirmDialog({ open, copy, msLeft, onConfirm, onCancel }: CountdownConfirmDialogProps) {
  const locked = msLeft > 0
  const filled = Math.min(1, Math.max(0, 1 - msLeft / READ_LOCK_MS))
  return (
    <Modal
      open={open}
      onClose={onCancel}
      size="md"
      title={copy.title}
      footer={
        <div className="flex items-center justify-end gap-2">
          <Button type="button" variant="secondary" data-autofocus onClick={onCancel}>
            Cancel
          </Button>
          <button
            type="button"
            disabled={locked}
            onClick={onConfirm}
            onKeyDown={ignoreRepeat}
            className="lm-cd inline-flex items-center justify-center gap-2 rounded-md px-4 py-2.5 text-label"
          >
            {locked ? <span className="lm-cd-fill" aria-hidden="true" style={{ transform: `scaleX(${filled})` }} /> : null}
            <span>{copy.action}</span>
            {locked ? (
              <span className="font-mono tabular-nums" aria-hidden="true">
                · {Math.ceil(msLeft / 1000)}
              </span>
            ) : null}
          </button>
        </div>
      }
    >
      <ul className="lm-confirm-lines m-0 list-none p-0">
        {copy.lines.map(({ icon, text }) => {
          const LineIconMark = ICONS[icon]
          return (
            <li key={text}>
              <LineIconMark size={17} aria-hidden="true" />
              <span>
                {text}
                {icon === "kept" && copy.blocked.length > 0 ? (
                  <ul className="lm-confirm-blocked m-0 mt-1.5 list-none p-0 text-body-sm text-on-surface-variant">
                    {copy.blocked.map((row) => (
                      <li key={row}>{row}</li>
                    ))}
                  </ul>
                ) : null}
              </span>
            </li>
          )
        })}
      </ul>
    </Modal>
  )
}
