/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useEffect, useRef, useState } from "react"
import { Link, useParams, useSearchParams } from "react-router-dom"
import { CaretLeft } from "@phosphor-icons/react"
import { PageHeading } from "@/components/ui/page-heading"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { useStudentPaper } from "@/lib/hooks/useClassExams"
import { NOT_COUNTED_CHIP } from "@/lib/notCountedCopy"
import { useIsPhone } from "./useIsPhone"
import { teacherLoadFailureMessage } from "@/lib/teacherOutcome"
import { cn } from "@/lib/utils"
import { GradeChip } from "./components/GradeChip"
import { PaperAnswerPanel } from "./PaperAnswerPanel"
import { paperAnswerSubtitle } from "./paperAnswerView"
import { fullMarksNote } from "./papersViewModel"

export function StudentPaper() {
  const { studentId, attemptId } = useParams<{ studentId: string; attemptId: string }>()
  const [params, setParams] = useSearchParams()
  const [order, setOrder] = useState<"lost" | "paper">("lost")
  const isPhone = useIsPhone()
  const query = useStudentPaper(studentId, attemptId)
  const rows = useRef(new Map<string, HTMLButtonElement>())
  const restoreId = useRef<string | null>(null)
  useEffect(() => {
    if (!params.has("q") && restoreId.current) {
      rows.current.get(restoreId.current)?.focus()
      restoreId.current = null
    }
  }, [params])
  return (
    <QueryState
      query={query}
      srHeading="Student paper"
      skeleton={<SkeletonBlock className="h-[480px] rounded-card" />}
      error={{ heading: "Couldn't load this paper", body: teacherLoadFailureMessage }}
    >
      {(p) => {
        const lost = p.questions.filter((q) => q.marksLost > 0)
        const notCounted = p.questions.filter((q) => q.notCounted)
        const full = p.questions.length - lost.length - notCounted.length
        const list = order === "lost"
          ? [...lost].sort((a, b) => b.marksLost - a.marksLost).concat(notCounted)
          : p.questions
        const requestedId = params.get("q")
        const selectedId = list.some((q) => q.questionResultId === requestedId)
          ? requestedId
          : isPhone ? null : list[0]?.questionResultId ?? null
        const index = list.findIndex((q) => q.questionResultId === selectedId)
        const current = index >= 0 ? list[index] : null
        const select = (id: string | null) => setParams(id ? { q: id } : {})
        return (
          <div className="grid gap-3">
            <header className="flex items-end gap-4 pb-2.5">
              <div className="min-w-0 flex-1">
                <Link to={`/teacher/students/${p.studentId}`} className="mb-1.5 inline-flex min-h-11 items-center gap-1.5 text-sm font-semibold text-primary">
                  <CaretLeft aria-hidden /> {p.displayName}
                </Link>
                <PageHeading repeatsTitle={false} className="text-xl font-extrabold md:text-3xl md:leading-[1.1]">{p.code} · {p.session}</PageHeading>
                <div className="mt-1 font-mono text-dense font-semibold text-on-surface-variant">
                  {p.awardedMarks}/{p.maximumMarks}{p.answersToReview ? ` · ${p.answersToReview} ${p.answersToReview === 1 ? "answer" : "answers"} to review` : ""}
                </div>
              </div>
              <GradeChip grade={p.grade} size="lg" />
            </header>
            <div className="grid min-h-0 md:grid-cols-[420px_minmax(0,1fr)]">
              <div className={cn("grid content-start gap-1 border-outline-variant bg-surface-container-low px-3.5 py-[18px] md:border-e", current && "max-md:hidden")}>
                <ToggleGroup type="single" value={order} onValueChange={(v) => v && setOrder(v as "lost" | "paper")} aria-label="Order" className="mb-1.5 inline-flex justify-self-start rounded-xl bg-surface-container p-[3px]">
                  <ToggleGroupItem value="lost" className="min-h-11 rounded-row px-3 text-sm font-bold text-on-surface-variant data-[state=on]:bg-surface-container-lowest data-[state=on]:text-primary md:min-h-0 md:py-1.5">Marks lost</ToggleGroupItem>
                  <ToggleGroupItem value="paper" className="min-h-11 rounded-row px-3 text-sm font-bold text-on-surface-variant data-[state=on]:bg-surface-container-lowest data-[state=on]:text-primary md:min-h-0 md:py-1.5">Question order</ToggleGroupItem>
                </ToggleGroup>
                {list.length === 0 ? (
                  <p className="px-2.5 py-3 text-sm text-on-surface-variant">
                    {p.questions.length === 0 ? "No answers are available for this paper yet." : "No marks lost. Choose Question order to see every answer."}
                  </p>
                ) : null}
                {list.map((q) => (
                  <button
                    key={q.questionResultId}
                    ref={(node) => { if (node) rows.current.set(q.questionResultId, node); else rows.current.delete(q.questionResultId) }}
                    type="button"
                    aria-pressed={q.questionResultId === selectedId}
                    onClick={() => select(q.questionResultId)}
                    className={cn(
                      "grid min-h-11 grid-cols-[44px_minmax(0,1fr)_auto] items-center gap-3 rounded-button p-2.5 text-start",
                      q.questionResultId === selectedId && "bg-surface-container-lowest shadow-[inset_0_0_0_2px_var(--color-primary)]",
                    )}
                  >
                    <span className="font-mono text-md font-bold text-primary">Q{q.questionId}</span>
                    <span className="min-w-0">
                      <b className="block truncate text-md font-semibold">{q.topic ?? "Question"}</b>
                      <span className="flex items-center gap-1.5 text-dense text-on-surface-variant">
                        <i className={cn("size-2 rounded-full", q.notCounted || q.awarded === null ? "bg-on-surface-variant" : q.marksLost > 0 ? "bg-error" : "bg-success")} aria-hidden />
                        {q.notCounted ? NOT_COUNTED_CHIP : q.awarded === null ? "Blank" : q.reviewItemId ? "To review" : q.marksLost > 0 ? `${q.marksLost} lost` : "Full marks"}
                      </span>
                    </span>
                    <span className={cn("font-display text-2xl leading-none font-extrabold", !q.notCounted && q.marksLost === 0 && "text-success-text")}>
                      <bdi dir="ltr">{q.awarded ?? "–"}<small className="text-sm text-on-surface-variant">/{q.maximum}</small></bdi>
                    </span>
                  </button>
                ))}
                {order === "lost" && full > 0 ? (
                  <div className="px-2.5 py-2 text-sm font-semibold text-on-surface-variant">{fullMarksNote(full)}</div>
                ) : null}
              </div>
              {current ? (
                <div className="grid min-h-0 content-start md:px-5 md:pt-4">
                  <PaperAnswerPanel
                    phone={isPhone}
                    onBack={() => { restoreId.current = current.questionResultId; select(null) }}
                    pos={index + 1}
                    total={list.length}
                    onPrev={() => index > 0 && select(list[index - 1].questionResultId)}
                    onNext={() => index < list.length - 1 && select(list[index + 1].questionResultId)}
                    answer={{
                      key: current.questionResultId,
                      reviewItemId: current.reviewItemId,
                      title: `${p.displayName} · Q${current.questionId}`,
                      subtitle: paperAnswerSubtitle(current.topic, current.awarded, current.maximum, p.code),
                      studentHref: `/teacher/students/${p.studentId}`,
                      transcription: current.studentAnswer,
                      expected: current.expectedAnswer,
                      topic: current.topic,
                      feedback: current.feedback,
                      awarded: current.awarded,
                      maximum: current.maximum,
                    }}
                  />
                </div>
              ) : null}
            </div>
          </div>
        )
      }}
    </QueryState>
  )
}
