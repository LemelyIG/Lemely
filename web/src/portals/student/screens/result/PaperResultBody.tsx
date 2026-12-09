/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useEffect, useRef } from "react"
import { useNavigate } from "react-router-dom"
import { NOT_COUNTED_HEADING } from "@/lib/notCountedCopy"
import type { PaperResult } from "@/lib/paperResultTypes"
import { FirstPaperNote } from "./FirstPaperNote"
import { FullMarksNote } from "./FullMarksNote"
import { NextStepCard } from "./NextStepCard"
import { NoDetailNote } from "./NoDetailNote"
import { ResultHero } from "./ResultHero"
import { ResultTitleRow } from "./ResultTitleRow"
import { RevealOverlay } from "./RevealOverlay"
import { WinRows } from "./WinRows"
import { DeletePaperControl } from "./DeletePaperButton"
import {
  binnyMoodFor, firstPaperLabel, fullMarksChip, nextStep, paperMeta, questionLabel, resultLayout, subjectTitle, winRows,
} from "./resultModel"
import "./result.css"

/*
 * The S1 page for a loaded result, shared by the student root and the parent
 * root. Phone: one column. Tablet: the same column, centred at the reading width.
 * Desktop (shell-lg): the title row on top, then hero and next step on the left
 * (sticky) and the rows on the right.
 */
export function PaperResultBody({
  result, shareHandler, deleteAttemptId, revealing, docked, onDocked, expanded, onExpand,
}: {
  result: PaperResult
  shareHandler?: () => void
  deleteAttemptId?: string | null
  /** The reveal overlay is up. */
  revealing: boolean
  /** The overlay just handed over: the card Binny pops in. */
  docked: boolean
  onDocked: () => void
  expanded: boolean
  onExpand: () => void
}) {
  const navigate = useNavigate()
  const layout = resultLayout(result)
  const rows = winRows(result)
  const notCounted = result.questions.filter((question) => question.notCounted)
  const step = nextStep(result, rows)
  const isStudent = result.viewer === "student"
  const shown = !revealing
  const headingRef = useRef<HTMLHeadingElement>(null)

  // The overlay has just closed: put focus on the page's own heading, not back on whatever opened it.
  useEffect(() => {
    if (docked) headingRef.current?.focus()
  }, [docked])

  const left = (
    <div className="grid content-start gap-4 shell-lg:sticky shell-lg:top-4">
      {layout === "full" ? (
        <ResultHero result={result} variant="dark" />
      ) : (
        <ResultHero
          result={result}
          variant="light"
          chip={
            layout === "first_paper"
              ? { label: firstPaperLabel(result), tone: "info" }
              : layout === "full_marks"
                ? { label: fullMarksChip, tone: "ok" }
                : undefined
          }
        />
      )}
      {layout === "full" && step && isStudent ? (
        <NextStepCard
          step={step}
          binnyMood={binnyMoodFor(result.grade)}
          binnyPops={docked}
          showBinny={!revealing}
          onPractise={() => step.primary.href && navigate(step.primary.href)}
          onPlan={() => step.studyPlanHref && navigate(step.studyPlanHref)}
          onScan={() => navigate(step.scanHref)}
        />
      ) : null}
      {layout === "first_paper" && isStudent ? <FirstPaperNote onScan={() => navigate("/student/correct")} /> : null}
      {layout === "full_marks" && isStudent ? (
        <FullMarksNote showBinny={!revealing} onScan={() => navigate("/student/correct")} onShare={shareHandler} />
      ) : null}
      {layout === "full_marks" && !isStudent ? (
        <p className="text-display-xs text-primary">Nothing to win back on this one.</p>
      ) : null}
      {layout === "no_detail" ? <NoDetailNote /> : null}
    </div>
  )

  const right =
    layout === "full" || layout === "first_paper" ? (
      <div className="grid content-start gap-4">
        <WinRows result={result} rows={rows} expanded={expanded} onExpand={onExpand} />
      </div>
    ) : null

  return (
    <>
      <div className="s1-rise" data-shown={shown}>
        <div
          className={
            right
              ? "mx-auto grid w-full max-w-(--container-read) gap-4 shell-lg:max-w-none shell-lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] shell-lg:items-start shell-lg:gap-x-8"
              : "mx-auto grid w-full max-w-(--container-read) gap-4"
          }
        >
          <div className={right ? "shell-lg:col-span-2" : undefined}>
            <ResultTitleRow headingRef={headingRef} title={subjectTitle(result)} meta={paperMeta(result)} onShare={shareHandler} />
          </div>
          {left}
          {right}
          {notCounted.length > 0 && (
            <section aria-labelledby="s1-not-counted" className={right ? "shell-lg:col-span-2" : undefined}>
              <h2 id="s1-not-counted" className="s1-sec text-on-surface">{NOT_COUNTED_HEADING}</h2>
              <ul className="mt-1 grid gap-1 text-body-md text-on-surface-variant">
                {notCounted.map((question) => (
                  <li key={question.questionResultId}>
                    {questionLabel(question.questionId)} · {question.awardedMarks}/{question.maxMarks}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {isStudent && deleteAttemptId && result.subjectCode ? (
            <div className={right ? "shell-lg:col-start-2" : undefined}>
              <DeletePaperControl attemptId={deleteAttemptId} subjectCode={result.subjectCode} />
            </div>
          ) : null}
        </div>
      </div>
      {revealing && isStudent ? <RevealOverlay result={result} onDocked={onDocked} /> : null}
    </>
  )
}
