/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState, type ReactNode } from "react"
import { HairRow, HairRows } from "@/components/redesign"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { useReshareClassPaper, useUnshareClassPaper } from "@/lib/hooks/useTeacherApi"
import { classPaperActionFailureMessage } from "@/lib/teacherOutcome"
import { unshareConsequence } from "@/lib/teacherPaperDeletion"
import { cn } from "@/lib/utils"
import type { StudentRowModel } from "../papersViewModel"
import { GradeChip } from "./GradeChip"

const DELTA_TONE = { up: "text-success-text", down: "text-error", neutral: "text-on-surface-variant" } as const

function Reshare({ classId, row }: { classId: string; row: StudentRowModel }) {
  const reshare = useReshareClassPaper()
  const [error, setError] = useState<string | null>(null)
  return (
    <div className="flex flex-col items-end gap-1">
      <Button
        size="sm"
        variant="secondary"
        className="border-0 bg-primary-container text-on-primary-container hover:bg-primary-container"
        aria-label={`Reshare ${row.name}’s paper with the class`}
        loading={reshare.isPending}
        onClick={() => {
          setError(null)
          reshare.mutate({ classId, attemptId: row.attemptId }, { onError: (e) => setError(classPaperActionFailureMessage(e)) })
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

function Unshare({ classId, row }: { classId: string; row: StudentRowModel }) {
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
            { onSuccess: () => setOpen(false), onError: (e) => setError(classPaperActionFailureMessage(e)) },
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

function Lead({ row }: { row: StudentRowModel }) {
  return (
    <span
      aria-hidden
      className={cn("grid size-7 place-items-center rounded-full bg-primary-container text-[12px] font-bold text-primary", row.unshared && "opacity-50")}
    >
      {row.initials}
    </span>
  )
}

function Name({ row }: { row: StudentRowModel }) {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span className={cn("truncate", row.unshared && "opacity-50")}>{row.name}</span>
      {row.unshared ? <Chip tone="neutral">Unshared</Chip> : null}
    </span>
  )
}

function Score({ row }: { row: StudentRowModel }) {
  return (
    <span className={cn("flex items-center gap-3.5", row.unshared && "opacity-50")}>
      <span className="font-mono text-[15px] font-bold tabular-nums">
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
 * A row that opens the student and also offers Unshare. HairRow makes the whole row one button, and a button
 * may not hold another, so the open action and Unshare sit side by side inside one hairline list item.
 */
function OpenWithUnshare({ row, classId, selected, onOpen }: { row: StudentRowModel; classId: string; selected: boolean; onOpen: () => void }): ReactNode {
  return (
    <li className="rd-hairrow-item flex items-center gap-2">
      <button type="button" aria-current={selected ? "true" : undefined} onClick={onOpen} className={cn("rd-hairrow min-w-0 flex-1", selected && "rd-selected")}>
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
      </button>
      <Unshare classId={classId} row={row} />
    </li>
  )
}

/** The class's students on one exam. Unshared papers stay visible, dimmed, with Reshare (D9); they never open. */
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
  return (
    <HairRows aria-label="Students">
      {rows.map((row) => {
        const selected = row.attemptId === selectedAttemptId
        if (showUnshare && !row.unshared) {
          return <OpenWithUnshare key={row.attemptId} row={row} classId={classId} selected={selected} onOpen={() => onOpen(row)} />
        }
        return (
          <HairRow
            key={row.attemptId}
            selected={selected}
            onClick={row.unshared ? undefined : () => onOpen(row)}
            leading={<Lead row={row} />}
            title={<Name row={row} />}
            trailing={
              row.unshared ? (
                <span className="flex items-center gap-3.5">
                  <Score row={row} />
                  <Reshare classId={classId} row={row} />
                </span>
              ) : (
                <Score row={row} />
              )
            }
          />
        )
      })}
    </HairRows>
  )
}
