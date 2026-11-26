/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { useNavigate } from "react-router-dom"
import { Button } from "@/components/ui/button"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { ClassExam } from "@/lib/classExamTypes"
import { useReference } from "@/lib/hooks/useReferenceApi"
import { LostMarks } from "./components/LostMarks"
import { NeedsStrip } from "./components/NeedsStrip"
import { QuestionBars } from "./components/QuestionBars"
import { SectionTitle } from "./components/SectionTitle"
import { Spread } from "./components/Spread"
import { StudentRows } from "./components/StudentRows"
import {
  examGrades,
  examScreenState,
  histogramColumns,
  lostMarks,
  lowestStudents,
  needsItems,
  questionBars,
  sparseLine,
  studentRows,
} from "./papersViewModel"

const PHONE_TAB =
  "min-h-11 rounded-row px-3 text-dense font-bold text-on-surface-variant data-[state=on]:bg-surface-container-lowest data-[state=on]:text-primary"

/**
 * The exam's calm summary (frames X5, T_X5, M_exam, Z_exam_sparse): the problems strip, the class
 * average beside its grade spread, where marks were lost, and the students. With too few papers for
 * a class picture it says how many are in, offers Add papers and lists who is marked so far. On the
 * phone the lost marks and the students share one switch instead of stacking.
 */
export function ExamSummary({
  exam,
  selectedQuestion,
  onSelectQuestion,
}: {
  exam: ClassExam
  /** The question whose answers are open, marked in the rows. */
  selectedQuestion?: string | null
  /** Opens a question's answers. Without it the controls that would call it do not render. */
  onSelectQuestion?: (questionId: string) => void
}) {
  const navigate = useNavigate()
  const [showAll, setShowAll] = useState(false)
  const [phoneTab, setPhoneTab] = useState<"questions" | "students">("questions")
  const sparse = examScreenState(exam) === "sparse"
  const { data: reference } = useReference()
  const cols = histogramColumns(exam.gradeCounts, examGrades(reference, exam.code))
  const openStudent = (studentId: string) => navigate(`/teacher/students/${studentId}`)
  const assign = () => navigate("/teacher/quizzes?new=1")
  const needs = needsItems(exam, exam.classId)
  const all = studentRows(exam)

  if (sparse) {
    const line = sparseLine(exam)
    return (
      <div className="grid max-w-[1000px] gap-6">
        <div className="flex flex-col gap-4 rounded-tile bg-primary-container px-[18px] py-4 md:flex-row md:items-center">
          <div className="flex-1">
            <b className="text-base font-bold text-primary">{line.title}</b>
            <p className="mt-0.5 text-sm text-primary">{line.body}</p>
          </div>
          <Button variant="primary" className="max-md:min-h-11" onClick={() => navigate("/teacher/grading")}>
            Add papers
          </Button>
        </div>
        <Spread
          average={exam.average}
          caption={`average so far · ${exam.paperCount} paper${exam.paperCount === 1 ? "" : "s"}`}
          columns={cols}
          ghost
        />
        <section className="grid gap-1">
          <SectionTitle title="Marked so far" />
          <StudentRows rows={all} classId={exam.classId} examKey={exam.examKey} onOpen={(r) => openStudent(r.studentId)} showUnshare />
        </section>
      </div>
    )
  }

  return (
    <div className="grid max-w-[1000px] gap-6">
      <NeedsStrip items={needs} stacked={false} />
      <div className="max-md:hidden">
        <Spread average={exam.average} caption="class average" columns={cols} />
      </div>
      <div className="md:hidden">
        <Spread average={exam.average} caption="average" columns={cols} compact />
      </div>

      <section className="grid gap-2.5 max-md:hidden">
        <SectionTitle title="Where the class lost marks" />
        <div className="xl:hidden">
          <LostMarks
            items={lostMarks(exam)}
            layout="rows"
            selectedId={selectedQuestion ?? undefined}
            onSeeAnswers={onSelectQuestion}
            onAssign={assign}
          />
        </div>
        <div className="max-xl:hidden">
          <LostMarks items={lostMarks(exam)} layout="cards" onSeeAnswers={onSelectQuestion} onAssign={assign} />
        </div>
      </section>

      <section className="grid gap-1 max-md:hidden">
        <SectionTitle title="Students" hint={showAll ? `all ${all.length}` : "lowest first"} />
        <StudentRows
          rows={showAll ? all : lowestStudents(exam, 3)}
          classId={exam.classId}
          examKey={exam.examKey}
          onOpen={(r) => openStudent(r.studentId)}
          showUnshare={showAll}
        />
        <Button variant="text" size="sm" className="justify-self-start" onClick={() => setShowAll((v) => !v)}>
          {showAll ? "Show fewer" : `Show all ${all.length}`}
        </Button>
      </section>

      <section className="grid gap-3 md:hidden">
        <ToggleGroup
          type="single"
          value={phoneTab}
          onValueChange={(v) => v && setPhoneTab(v as "questions" | "students")}
          aria-label="Show"
          className="inline-flex justify-self-start rounded-xl bg-surface-container p-[3px]"
        >
          <ToggleGroupItem value="questions" className={PHONE_TAB}>
            Questions
          </ToggleGroupItem>
          <ToggleGroupItem value="students" className={PHONE_TAB}>
            Students
          </ToggleGroupItem>
        </ToggleGroup>
        {phoneTab === "questions" ? (
          <QuestionBars bars={questionBars(exam)} onSelect={onSelectQuestion} />
        ) : (
          <StudentRows rows={all} classId={exam.classId} examKey={exam.examKey} onOpen={(r) => openStudent(r.studentId)} showUnshare />
        )}
      </section>
    </div>
  )
}
