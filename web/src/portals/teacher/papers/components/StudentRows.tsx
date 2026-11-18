/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { HairRow, HairRows } from "@/components/redesign"
import { Chevron } from "@/components/redesign/icons"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { useReshareClassPaper, useUnshareClassPaper } from "@/lib/hooks/useTeacherApi"
import { classPaperActionFailureMessage } from "@/lib/teacherOutcome"
import { unshareConsequence } from "@/lib/teacherPaperDeletion"
import { cn } from "@/lib/utils"
import type { StudentRowModel } from "../papersViewModel"
import { createFocusHandoff, type FocusHandoff } from "./focusHandoff"
import { GradeChip } from "./GradeChip"

const DELTA_TONE = { up: "text-success-text", down: "text-error", neutral: "text-on-surface-variant" } as const

function Reshare({ classId, row, handoff }: { classId: string; row: StudentRowModel; handoff: FocusHandoff }) {
  const reshare = useReshareClassPaper()
  const [error, setError] = useState<string | null>(null)
  return (
    <div className="flex flex-col items-end gap-1">
      <Button
        ref={handoff.claim(row.attemptId, "reshare")}
        size="sm"
        variant="secondary"
        className="border-0 bg-primary-container text-on-primary-container hover:bg-primary-container"
        aria-label={`Reshare ${row.name}’s paper with the class`}
        loading={reshare.isPending}
        onClick={() => {
          setError(null)
          reshare.mutate(
            { classId, attemptId: row.attemptId },
            {
              // This button unmounts when the row comes back shared; the row's open button takes focus.
              onSuccess: () => handoff.request(row.attemptId, "open"),
              onError: (e) => setError(classPaperActionFailureMessage(e)),
            },
          )
        }}
      >
        Reshare
      </Button>
      {error ? (
        <p role="alert" className="max-w-[28ch] text-end text-body-sm text-error">
          {error}
        </p>
      ) : null}
    </div>
  )
}

function Unshare({ classId, row, handoff }: { classId: string; row: StudentRowModel; handoff: FocusHandoff }) {
  const unshare = useUnshareClassPaper()
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  return (
    <>
      <Button
        size="sm"
        variant="ghost"
        aria-label={`Unshare ${row.name}’s paper from the class`}
        onClick={() => {
          setError(null)
          setOpen(true)
        }}
      >
        Unshare
      </Button>
      <ConfirmModal
        destructive={false}
        open={open}
        title="Unshare this paper from the class?"
        consequence={unshareConsequence(`${row.name}’s paper`)}
        confirmLabel="Unshare"
        pendingLabel="Unsharing…"
        pending={unshare.isPending}
        error={error}
        onConfirm={() =>
          unshare.mutate(
            { classId, attemptId: row.attemptId },
            {
              onSuccess: () => {
                setOpen(false)
                // This button unmounts when the row comes back unshared; Reshare takes focus.
                handoff.request(row.attemptId, "reshare")
              },
              onError: (e) => setError(classPaperActionFailureMessage(e)),
            },
          )
        }
        onCancel={() => {
          setOpen(false)
          setError(null)
        }}
      />
    </>
  )
}

/* Unshared reads as muted ink, never as a fade: opacity drags real text under 4.5:1. The Unshared chip is the state cue. */
const MUTED = "text-on-surface-variant"

function Lead({ row }: { row: StudentRowModel }) {
  return (
    <span
      aria-hidden
      className={cn(
        "grid size-7 place-items-center rounded-full text-[12px] font-bold",
        row.unshared ? `bg-surface-container-high ${MUTED}` : "bg-primary-container text-primary",
      )}
    >
      {row.initials}
    </span>
  )
}

function Name({ row }: { row: StudentRowModel }) {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span className={cn("truncate", row.unshared && MUTED)}>{row.name}</span>
      {row.unshared ? <Chip tone="neutral">Unshared</Chip> : null}
    </span>
  )
}

function Score({ row }: { row: StudentRowModel }) {
  return (
    <span className="flex items-center gap-3.5">
      <span className={cn("font-mono text-[15px] font-bold tabular-nums", row.unshared && MUTED)}>
        {row.marks}
        <small className="font-semibold text-on-surface-variant">/{row.outOf}</small>
      </span>
      <GradeChip grade={row.grade} />
      <span className={cn("w-12 font-mono text-[12.5px] font-semibold tabular-nums max-md:hidden", row.delta ? DELTA_TONE[row.delta.tone] : null)}>
        {row.delta?.text ?? ""}
      </span>
    </span>
  )
}

/**
 * A row that opens the student. HairRow makes the whole row one button and cannot hand that button out as a ref,
 * so the row is drawn here with the same markup; this is what lets focus land on it after a Reshare. With Unshare
 * on, the open action and Unshare sit side by side inside one hairline list item (a button may not hold another).
 */
function OpenRow({
  row,
  classId,
  selected,
  onOpen,
  showUnshare,
  handoff,
}: {
  row: StudentRowModel
  classId: string
  selected: boolean
  onOpen: () => void
  showUnshare: boolean
  handoff: FocusHandoff
}) {
  return (
    <li className={cn("rd-hairrow-item", showUnshare && "flex items-center gap-2")}>
      <button
        ref={handoff.claim(row.attemptId, "open")}
        type="button"
        aria-current={selected ? "true" : undefined}
        onClick={onOpen}
        className={cn("rd-hairrow", showUnshare && "min-w-0 flex-1", selected && "rd-selected")}
      >
        <span className="rd-hr-lead">
          <Lead row={row} />
        </span>
        <span className="rd-at">
          <b>
            <Name row={row} />
          </b>
        </span>
        <span className="rd-hr-trail">
          <Score row={row} />
        </span>
        {showUnshare ? null : <Chevron />}
      </button>
      {showUnshare ? <Unshare classId={classId} row={row} handoff={handoff} /> : null}
    </li>
  )
}

/** The class's students on one exam. Unshared papers stay visible, muted, with Reshare (D9); they never open. */
export function StudentRows({
  rows,
  classId,
  onOpen,
  selectedAttemptId,
  showUnshare,
}: {
  rows: StudentRowModel[]
  classId: string
  onOpen: (row: StudentRowModel) => void
  selectedAttemptId?: string
  showUnshare?: boolean
}) {
  const [handoff] = useState(createFocusHandoff)
  return (
    <HairRows aria-label="Students">
      {rows.map((row) => {
        if (!row.unshared) {
          return (
            <OpenRow
              key={row.attemptId}
              row={row}
              classId={classId}
              selected={row.attemptId === selectedAttemptId}
              onOpen={() => onOpen(row)}
              showUnshare={Boolean(showUnshare)}
              handoff={handoff}
            />
          )
        }
        return (
          <HairRow
            key={row.attemptId}
            selected={row.attemptId === selectedAttemptId}
            leading={<Lead row={row} />}
            title={<Name row={row} />}
            trailing={
              <span className="flex items-center gap-3.5">
                <Score row={row} />
                <Reshare classId={classId} row={row} handoff={handoff} />
              </span>
            }
          />
        )
      })}
    </HairRows>
  )
}
