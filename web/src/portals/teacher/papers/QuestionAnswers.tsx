/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretLeft } from "@phosphor-icons/react"
import { useCallback, useEffect, useRef, useState } from "react"
import { useNavigate } from "react-router-dom"
import { Button } from "@/components/ui/button"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { ClassExam, ExamQuestionAnswers } from "@/lib/classExamTypes"
import { useExamQuestionAnswers } from "@/lib/hooks/useClassExams"
import { NOT_COUNTED_CELL_LABEL } from "@/lib/notCountedCopy"
import { teacherLoadFailureMessage } from "@/lib/teacherOutcome"
import { cn } from "@/lib/utils"
import { focusDecision, openerKey, restoreOpenerFocus } from "./components/answersFocus"
import { PaperAnswerPanel } from "./PaperAnswerPanel"
import { paperAnswerSubtitle } from "./paperAnswerView"
import { useIsPhone } from "./useIsPhone"
import { RefreshNotice } from "./components/RefreshNotice"
import { refreshGate } from "./components/refreshGate"
import { SectionTitle } from "./components/SectionTitle"
import { answerSort, answersUnderHalf, initials } from "./papersViewModel"

const ORDER_ITEM =
  "min-h-11 rounded-row px-3 text-dense font-bold text-on-surface-variant data-[state=on]:bg-surface-container-lowest data-[state=on]:text-primary md:min-h-0 md:py-1.5"

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

function AnswersBody({
  exam,
  data,
  attemptId,
  backLabel,
  onSelectAnswer,
  onClose,
}: {
  exam: ClassExam
  data: ExamQuestionAnswers
  attemptId: string | null
  backLabel: string
  onSelectAnswer: (attemptId: string) => void
  onClose: () => void
}) {
  const navigate = useNavigate()
  const isPhone = useIsPhone()
  const [order, setOrder] = useState<"lowest" | "highest">("lowest")
  const rootRef = useRef<HTMLDivElement>(null)
  const panelHeading = useRef<HTMLDivElement>(null)
  const wasOpen = useRef(false)
  const lastOpen = useRef("")
  const list = answerSort(data.answers, order)
  const index = list.findIndex((x) => x.attemptId === attemptId)
  const current = index >= 0 ? list[index] : null
  const openId = current?.attemptId ?? null
  const underHalf = answersUnderHalf(data.answers)

  // The answers replace the pane the teacher pressed in, so focus lands on this question's heading once, as it
  // mounts; with an answer already open (a link) the panel's heading takes it below instead.
  const openAtMount = useRef(openId !== null)
  const focusTitle = useCallback((el: HTMLElement | null) => {
    if (el && !openAtMount.current) el.focus()
  }, [])

  // Opening an answer moves focus into the panel (on the phone the list is hidden, and the row would lose it);
  // closing it puts focus back on the row that opened it. Stepping between answers leaves focus where it is.
  useEffect(() => {
    const active = document.activeElement
    const focusAvailable = active === document.body || Boolean(active?.closest("[data-opener^='answer:']"))
    const decision = focusDecision(wasOpen.current, openId !== null, focusAvailable)
    if (openId !== null) lastOpen.current = openId
    if (decision === "heading") panelHeading.current?.focus()
    if (decision === "opener") restoreOpenerFocus(rootRef.current, { kind: "answer", attemptId: lastOpen.current })
    wasOpen.current = openId !== null
  }, [openId])

  return (
    <div ref={rootRef} className={cn("grid min-h-0 gap-0", current && "xl:grid-cols-[minmax(0,1fr)_400px]")}>
      <div className={cn("grid content-start gap-3.5 xl:pe-5", current && "max-md:hidden")}>
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="text" size="sm" className="max-md:min-h-11" onClick={onClose}>
            <CaretLeft aria-hidden />{backLabel}
          </Button>
          <div ref={focusTitle} tabIndex={-1} className="outline-none">
            <SectionTitle
              title={`Q${data.questionId} · ${data.topic ?? "Question"}`}
              hint={`${plural(data.maximumMarks, "mark", "marks")} · ${data.notCounted ? NOT_COUNTED_CELL_LABEL : `class average ${data.averagePercent}%`} · ${plural(data.answers.length, "answer", "answers")}`}
            />
          </div>
          <ToggleGroup
            type="single"
            value={order}
            onValueChange={(v) => v && setOrder(v as "lowest" | "highest")}
            aria-label="Order"
            className="ms-auto inline-flex rounded-xl bg-surface-container p-[3px]"
          >
            <ToggleGroupItem value="lowest" className={ORDER_ITEM}>
              Lowest first
            </ToggleGroupItem>
            <ToggleGroupItem value="highest" className={ORDER_ITEM}>
              Highest first
            </ToggleGroupItem>
          </ToggleGroup>
        </div>
        {data.answers.length === 0 ? (
          <p className="rounded-inner bg-surface-container-low px-4 py-3.5 text-md font-semibold text-on-surface">No answers for this question yet.</p>
        ) : (
          <>
            {underHalf > 0 ? (
              <div className="flex items-center gap-3.5 rounded-inner bg-primary-container px-4 py-3.5">
                <p className="flex-1 text-md leading-[1.35] font-semibold text-primary">{plural(underHalf, "student", "students")} scored under half.</p>
                <Button variant="primary" onClick={() => navigate("/teacher/quizzes?new=1")}>
                  Assign practice
                </Button>
              </div>
            ) : null}
            <ul className="grid">
              {list.map((x) => (
                <li key={x.attemptId}>
                  <button
                    type="button"
                    aria-pressed={x.attemptId === attemptId}
                    data-opener={openerKey({ kind: "answer", attemptId: x.attemptId })}
                    onClick={() => onSelectAnswer(x.attemptId)}
                    className={cn(
                      "grid min-h-11 w-full grid-cols-[28px_minmax(0,1fr)_minmax(0,1.4fr)_70px] items-center gap-4 rounded-xl px-2 py-2.5 text-start max-md:grid-cols-[28px_minmax(0,1fr)_60px]",
                      "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-safe:transition-colors motion-safe:duration-150",
                      x.attemptId === attemptId
                        ? "bg-surface-container-lowest shadow-[inset_0_0_0_2px_var(--color-primary)]"
                        : "[@media(hover:hover)]:hover:bg-surface-container-low",
                    )}
                  >
                    <span className="grid size-7 place-items-center rounded-full bg-primary-container text-xs font-bold text-primary">{initials(x.displayName)}</span>
                    <b className="truncate text-sm font-semibold">{x.displayName}</b>
                    <span className="truncate rounded-lg bg-surface-container-lowest px-2.5 py-1.5 text-dense italic shadow-[inset_0_0_0_1px_var(--color-outline)] max-md:hidden">
                      {x.studentAnswer ?? (x.awarded === null ? "Blank" : "—")}
                    </span>
                    <span
                      className={cn(
                        "text-end font-display text-2xl leading-none font-extrabold",
                        x.awarded === x.maximum ? "text-success-text" : (x.awarded ?? 0) < x.maximum / 2 ? "text-error" : "text-on-surface",
                      )}
                    >
                      <bdi dir="ltr">
                        {x.awarded ?? "–"}
                        <small className="text-sm text-on-surface-variant">/{x.maximum}</small>
                      </bdi>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
      {current ? (
        <div ref={panelHeading} tabIndex={-1} role="region" aria-label={`${current.displayName}'s answer to question ${data.questionId}`} className="outline-none">
          <PaperAnswerPanel
            phone={isPhone}
            onBack={() => onSelectAnswer("")}
            pos={index + 1}
            total={list.length}
            onPrev={() => index > 0 && onSelectAnswer(list[index - 1].attemptId)}
            onNext={() => index < list.length - 1 && onSelectAnswer(list[index + 1].attemptId)}
            answer={{
              key: current.questionResultId,
              reviewItemId: current.reviewItemId,
              title: `${current.displayName} · Q${data.questionId}`,
              subtitle: paperAnswerSubtitle(data.topic, current.awarded, current.maximum, exam.code),
              studentHref: `/teacher/students/${current.studentId}`,
              transcription: current.studentAnswer,
              expected: null,
              topic: data.topic,
              feedback: null,
              awarded: current.awarded,
              maximum: current.maximum,
            }}
          />
        </div>
      ) : null}
    </div>
  )
}

/**
 * Every student's answer to one question (frames X6 and M_answer, the Q1 behaviour): lowest first by default,
 * who scored under half, and the chosen answer read-only beside the list at xl, below it on a tablet and full
 * screen on the phone. `backLabel` names where Back leads (the summary or the heatmap it was opened from).
 * It adds no page heading: the exam's own is the one. A failed refresh keeps the list under a notice; a failed
 * first load says so, with a retry and the way back.
 */
export function QuestionAnswers({
  exam,
  questionId,
  attemptId,
  backLabel = "Summary",
  onSelectAnswer,
  onClose,
}: {
  exam: ClassExam
  questionId: string
  attemptId: string | null
  backLabel?: string
  onSelectAnswer: (attemptId: string) => void
  onClose: () => void
}) {
  const query = useExamQuestionAnswers(exam.classId, exam.examKey, questionId)
  const { refreshFailed, displayQuery } = refreshGate(query)
  return (
    <div className="grid gap-3.5">
      {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
      <QueryState
        query={displayQuery}
        skeleton={<SkeletonBlock className="h-[320px] rounded-tile" />}
        error={{
          heading: "Couldn’t load these answers",
          body: teacherLoadFailureMessage,
          secondaryAction: { label: `Back to ${backLabel}`, onClick: onClose },
        }}
      >
        {(data) => <AnswersBody exam={exam} data={data} attemptId={attemptId} backLabel={backLabel} onSelectAnswer={onSelectAnswer} onClose={onClose} />}
      </QueryState>
    </div>
  )
}
