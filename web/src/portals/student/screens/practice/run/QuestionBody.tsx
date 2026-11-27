/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V4 */
// web/src/portals/student/screens/practice/run/QuestionBody.tsx
import type { Ref } from "react"
import { Check } from "@phosphor-icons/react"
import { cn } from "@/lib/utils"
import type { AnswerInputKind, LocalAnswer } from "@/components/quiz/quizTakerData"
import type { PracticeRunQuestion } from "@/lib/practiceRunTypes"
import { mcqTiles } from "./practiceRunModel"
import { navigateRadioGroup } from "./radioNavigation"

const field =
  "w-full resize-none rounded-[16px] border-0 bg-surface-container-lowest px-3.5 py-3 font-mono text-[16px] leading-[1.5] text-on-surface shadow-[inset_0_0_0_1.5px_var(--md-outline)] outline-none focus:shadow-[inset_0_0_0_2px_var(--md-primary)] disabled:opacity-70"

export function QuestionBody({
  promptRef,
  question,
  kind,
  answer,
  locked,
  correct,
  dim,
  saveStatus,
  onAnswer,
  onChoose,
}: {
  promptRef?: Ref<HTMLDivElement>
  question: PracticeRunQuestion
  kind: AnswerInputKind
  answer: LocalAnswer
  locked: boolean
  /** The checked answer earned every mark. */
  correct: boolean
  dim: boolean
  saveStatus: "idle" | "saving" | "saved" | "error"
  onAnswer: (field: "answerText" | "workingText", value: string) => void
  onChoose: (option: string) => void
}) {
  const tiles = mcqTiles(question.mcqOptions ?? [])
  const selected = tiles.findIndex((tile) => tile.option === answer.answerText)
  return (
    <div className={cn("flex min-h-0 flex-1 flex-col gap-4 overflow-auto px-5 pb-3 pt-[18px]", dim && "opacity-40")}>
      <div ref={promptRef} tabIndex={-1} role="group" aria-label={`Question ${question.position}`} className="grid gap-4">
        <span className="font-sans text-[13px] font-semibold text-on-surface-variant">
          Question {question.position} · <span className="font-mono">{question.totalMarks}</span> mark{question.totalMarks === 1 ? "" : "s"}
        </span>
        <p className="m-0 whitespace-pre-line font-sans text-[19px] font-semibold leading-[1.5] text-on-surface [text-wrap:pretty]">{question.prompt}</p>
      </div>
      {kind === "mcq" ? (
        <div role="radiogroup" aria-label="Choose an answer" onKeyDown={navigateRadioGroup} className="grid grid-cols-2 gap-2.5">
          {tiles.map((t, index) => {
            const on = answer.answerText === t.option
            return (
              <button
                key={t.option}
                type="button"
                role="radio"
                aria-checked={on}
                tabIndex={index === Math.max(0, selected) ? 0 : -1}
                disabled={locked}
                onClick={() => onChoose(t.option)}
                className={cn(
                  "pr-tile relative grid min-h-[84px] place-items-center rounded-[18px] bg-surface-container-lowest text-[20px] text-on-surface sidebar:min-h-[110px] sidebar:text-[24px]",
                  "focus-visible:outline-[2.5px] focus-visible:outline-offset-[3px] focus-visible:outline-primary",
                  on && correct
                    ? "bg-success-container shadow-[inset_0_0_0_2.5px_var(--md-success-text)]"
                    : on
                      ? "bg-primary-container shadow-[inset_0_0_0_2.5px_var(--md-primary)]"
                      : "shadow-[inset_0_0_0_1.5px_var(--md-outline)]",
                )}
              >
                <span className="absolute start-2.5 top-2 font-sans text-[12px] font-bold text-on-surface-variant">{t.letter}</span>
                <span className={t.body ? "font-mono text-[18px]" : "font-mono font-bold"}>{t.body ?? t.letter}</span>
              </button>
            )
          })}
        </div>
      ) : (
        <>
          {kind === "structured" ? (
            <label className="grid gap-1.5 font-sans text-[13px] font-semibold text-on-surface-variant">
              <span>Your working</span>
              <textarea rows={4} value={answer.workingText ?? ""} disabled={locked} onChange={(e) => onAnswer("workingText", e.target.value)} className={field} />
            </label>
          ) : null}
          <label className="grid gap-1.5 font-sans text-[13px] font-semibold text-on-surface-variant">
            <span>Your final answer</span>
            <input value={answer.answerText ?? ""} disabled={locked} onChange={(e) => onAnswer("answerText", e.target.value)} className={field} />
          </label>
        </>
      )}
      <SaveLine status={saveStatus} />
    </div>
  )
}

function SaveLine({ status }: { status: "idle" | "saving" | "saved" | "error" }) {
  if (status === "idle") return null
  if (status === "error") {
    return (
      <p role="status" className="m-0 self-end font-sans text-[12.5px] text-error">
        We couldn't save this answer. It's kept on this device, and we'll send it again before you submit.
      </p>
    )
  }
  return (
    <span role="status" className="inline-flex items-center gap-1.5 self-end font-sans text-[12.5px] font-medium text-success-text">
      {status === "saved" ? <Check size={14} weight="bold" aria-hidden /> : null}
      {status === "saving" ? "Saving…" : "Saved"}
    </span>
  )
}
