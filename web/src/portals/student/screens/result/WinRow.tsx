/* Hallmark · pre-emit critique: P4 H4 E4 S5 R4 V3 */
import { CaretDown, CaretUp } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { AnswerCrop } from "./AnswerCrop"
import type { WinRow as Row } from "./resultModel"

/* What became of a challenge. Each state says its own thing; none is dressed as a win it is not. */
const ACTION_CHIP: Partial<Record<Row["action"]["kind"], { label: string; tone: "ok" | "neutral" | "info" }>> = {
  sent: { label: "Challenge sent", tone: "ok" },
  kept: { label: "Mark kept", tone: "neutral" },
  changed: { label: "Mark changed", tone: "ok" },
  teacher_checking: { label: "Teacher will check this one", tone: "info" },
  no_challenges_left: { label: "No challenges left", tone: "neutral" },
}

/* Mock .lr: a flat hairline row that steps up one tonal rung when open. A plain function, no hooks:
   the owner holds which row is open and which dialog is up. */
export function WinRow({
  row,
  attemptId,
  viewer,
  open,
  onToggle,
  onChallenge,
  onPractise,
  onSelfReview,
}: {
  row: Row
  attemptId: string
  viewer?: "student" | "parent"
  open: boolean
  onToggle: () => void
  onChallenge: (trigger: HTMLButtonElement) => void
  onPractise: () => void
  onSelfReview: (trigger: HTMLButtonElement) => void
}) {
  const chip = ACTION_CHIP[row.action.kind]
  return (
    <li className="s1-row" data-open={open}>
      <button
        type="button"
        className="s1-row-head"
        aria-expanded={open}
        data-row-toggle={row.id}
        onClick={onToggle}
      >
        <span className="s1-win">
          <b dir="ltr">{`+${row.lost}`}</b>
          <small>to win</small>
        </span>
        <span className="grid min-w-0 gap-px">
          <b className="s1-row-title">{row.title}</b>
          <span className="s1-row-why">{row.why}</span>
        </span>
        <span className="s1-chev" aria-hidden>
          {open ? <CaretUp size={16} weight="bold" /> : <CaretDown size={16} weight="bold" />}
        </span>
      </button>
      {open ? (
        <div className="s1-row-body">
          {row.hasCrop ? <AnswerCrop attemptId={attemptId} questionResultId={row.id} label={row.questionId} owner={viewer === "parent" ? "The" : "Your"} /> : null}
          {row.showScheme ? (
            <div>
              <span className="text-label-sm uppercase text-on-surface-variant">Mark scheme</span>
              <p className="s1-scheme">{row.schemeText}</p>
            </div>
          ) : null}
          <div className="s1-row-actions flex flex-wrap gap-2">
            {row.action.kind === "challenge" ? (
              <Button variant="secondary" className="s1-btn s1-tonal" data-print="hide" onClick={(e) => onChallenge(e.currentTarget)}>
                Challenge this mark
              </Button>
            ) : null}
            {row.action.kind === "join_class" ? (
              <p className="text-body-sm text-on-surface-variant">Join a class so a teacher can check your challenges.</p>
            ) : null}
            {chip ? <Chip tone={chip.tone}>{chip.label}</Chip> : null}
            {row.selfReviewable ? (
              <Button variant="secondary" className="s1-btn" data-print="hide" onClick={(e) => onSelfReview(e.currentTarget)}>
                Mark it yourself
              </Button>
            ) : null}
            {row.practiceHref && row.practiceLabel ? (
              <Button variant="primary" className="s1-btn" data-print="hide" onClick={onPractise}>
                {row.practiceLabel}
              </Button>
            ) : null}
          </div>
        </div>
      ) : null}
    </li>
  )
}
