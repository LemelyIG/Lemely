/* Hallmark · pre-emit critique: P4 H4 E4 S4 R3 V4 */
import { useCallback, useRef } from "react"
import { Button } from "@/components/ui/button"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import type { ClassExam } from "@/lib/classExamTypes"
import { useExamQuestionAnswers } from "@/lib/hooks/useClassExams"
import { teacherLoadFailureMessage } from "@/lib/teacherOutcome"
import { cn } from "@/lib/utils"
import { AnswerPreview } from "./components/AnswerPreview"
import { Heatmap } from "./components/Heatmap"
import { RefreshNotice } from "./components/RefreshNotice"
import { refreshGate } from "./components/refreshGate"
import { SectionTitle } from "./components/SectionTitle"
import { HEATMAP_LEGEND } from "./heatmapScale"
import { answerSort } from "./papersViewModel"

interface Selected {
  attemptId: string
  questionId: string
}

/**
 * The chosen cell's answer, beside the heatmap (frame F_X7). It reads the answers of that cell's question, so
 * Previous and Next step through the same question in the order the answers list uses (lowest first). It loads,
 * fails and refreshes on its own: the heatmap beside it never goes away. When it opens, focus moves to the
 * answer's heading once, so a keyboard user lands in it; stepping and picking other cells leave focus alone.
 */
function HeatmapAnswer({
  exam,
  selected,
  onSelectCell,
  onClose,
}: {
  exam: ClassExam
  selected: Selected
  onSelectCell: (attemptId: string, questionId: string) => void
  onClose: () => void
}) {
  const query = useExamQuestionAnswers(exam.classId, exam.examKey, selected.questionId)
  const { refreshFailed, displayQuery } = refreshGate(query)
  const wantsFocus = useRef(true)
  const opener = useRef(typeof document === "undefined" ? null : document.activeElement)
  const focusHeading = useCallback((el: HTMLElement | null) => {
    if (el && wantsFocus.current) {
      wantsFocus.current = false
      const active = el.ownerDocument.activeElement
      if (active === opener.current || active === el.ownerDocument.body) el.focus()
    }
  }, [])
  return (
    <div className="grid min-h-0 content-start gap-2.5">
      {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
      <QueryState
        query={displayQuery}
        skeleton={<SkeletonBlock className="h-[320px] rounded-[20px]" />}
        error={{
          heading: "Couldn’t load this answer",
          body: teacherLoadFailureMessage,
          compact: true,
          secondaryAction: { label: "Close", onClick: onClose },
        }}
      >
        {(data) => {
          const list = answerSort(data.answers, "lowest")
          const index = list.findIndex((x) => x.attemptId === selected.attemptId)
          const answer = index >= 0 ? list[index] : null
          if (!answer) {
            return (
              <div className="grid justify-items-start gap-2 rounded-[18px] bg-surface-container-low px-4 py-3.5">
                <p className="text-[14.5px] font-semibold text-on-surface">This answer isn’t available.</p>
                <Button variant="text" size="sm" onClick={onClose}>
                  Close
                </Button>
              </div>
            )
          }
          return (
            <AnswerPreview
              answer={answer}
              topic={data.topic}
              code={exam.code}
              headingRef={focusHeading}
              onPrev={index > 0 ? () => onSelectCell(list[index - 1].attemptId, selected.questionId) : undefined}
              onNext={index < list.length - 1 ? () => onSelectCell(list[index + 1].attemptId, selected.questionId) : undefined}
              onClose={onClose}
            />
          )
        }}
      </QueryState>
    </div>
  )
}

/**
 * The heatmap view (frame F_X7): what the colours mean, then every answer of the class. Choosing a cell
 * opens that answer beside the grid at lg and up (below the grid on a tablet); choosing a question header
 * hands the whole question to the screen. The phone has no heatmap switch, so the screen shows the summary there.
 */
export function ExamHeatmap({
  exam,
  selected,
  onSelectCell,
  onSelectQuestion,
  onClose,
}: {
  exam: ClassExam
  selected: Selected | null
  onSelectCell: (attemptId: string, questionId: string) => void
  onSelectQuestion: (questionId: string) => void
  onClose: () => void
}) {
  return (
    <section className={cn("grid min-w-0 gap-5", selected && "lg:grid-cols-[minmax(0,1fr)_400px]")}>
      <div className="grid min-w-0 content-start gap-3.5">
        <div className="grid gap-2">
          <SectionTitle title="Every answer" hint="tap a question for the whole class" />
          <div className="flex flex-wrap items-center gap-3.5 font-mono text-[12px] font-semibold text-on-surface-variant">
            <span>Lost</span>
            <span className="h-2.5 w-[120px] rounded-[5px]" style={{ background: HEATMAP_LEGEND.ramp }} aria-hidden />
            <span>Full</span>
            <span className="inline-flex items-center gap-1.5">
              <i className="h-3 w-3.5 rounded-[3px] border-[1.5px] border-dashed border-on-surface-variant" aria-hidden />
              <span>Blank</span>
            </span>
            <span className="inline-flex items-center gap-1.5">
              <i className="h-3 w-3.5 rounded-[3px] bg-error-container" aria-hidden />
              <span>Weak question</span>
            </span>
          </div>
        </div>
        <Heatmap exam={exam} selected={selected} selectedQuestion={selected?.questionId ?? null} onSelectCell={onSelectCell} onSelectQuestion={onSelectQuestion} />
      </div>
      {selected ? <HeatmapAnswer exam={exam} selected={selected} onSelectCell={onSelectCell} onClose={onClose} /> : null}
    </section>
  )
}
