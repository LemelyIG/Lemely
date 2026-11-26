/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useNavigate } from "react-router-dom"
import { Button } from "@/components/ui/button"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { useClassExams } from "@/lib/hooks/useClassExams"
import { teacherLoadFailureMessage } from "@/lib/teacherOutcome"
import { useClassDetailContext } from "../screens/ClassDetail"
import { ClassFirstRun } from "./components/ClassFirstRun"
import { ExamTile } from "./components/ExamTile"
import { GhostExamTiles } from "./components/GhostExamTiles"
import { NeedsStrip } from "./components/NeedsStrip"
import { RefreshNotice } from "./components/RefreshNotice"
import { classExamsState, examTileModel, needsItems } from "./papersViewModel"

function TilesSkeleton() {
  return (
    <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3" aria-busy="true">
      {[0, 1, 2].map((i) => (
        <SkeletonBlock key={i} className="h-[150px] rounded-tile" />
      ))}
    </div>
  )
}

/**
 * A class's marked exams (frames E3, Z_class, Z_class_sparse, M_empty): one tile per exam, the
 * problems strip above them, and the first-run walkthrough when nothing is marked yet. The class
 * header and the page's h1 come from ClassDetailLayout, so loading and error add no heading here.
 */
export function ClassExams() {
  const { classId } = useClassDetailContext()
  const navigate = useNavigate()
  const query = useClassExams(classId)
  const refreshFailed = query.status === "error" && query.data !== undefined
  const displayQuery = refreshFailed ? { ...query, status: "success" as const } : query
  const mark = () => navigate("/teacher/grading")

  return (
    <div className="grid gap-[18px]">
      {refreshFailed ? <RefreshNotice retry={query.refetch} pending={query.isFetching} /> : null}
      <QueryState
        query={displayQuery}
        skeleton={<TilesSkeleton />}
        error={{ heading: "Couldn't load this class's papers", body: teacherLoadFailureMessage }}
      >
        {(data) => {
          const state = classExamsState(data)
          if (state === "first-run") {
            return (
              <div className="grid gap-[18px]">
                <div className="md:hidden">
                  <ClassFirstRun className={data.className} compact onMark={mark} headingId="class-first-run-compact" />
                </div>
                <div className="grid gap-[18px] max-md:hidden">
                  <ClassFirstRun className={data.className} onMark={mark} />
                  <GhostExamTiles variant="first-run" onMark={mark} />
                </div>
              </div>
            )
          }
          const review = data.exams.reduce((n, e) => n + e.answersToReview, 0)
          return (
            <div className="grid gap-[18px]">
              <div className="flex items-center justify-between gap-4">
                <p className="font-mono text-dense-sm font-semibold text-on-surface-variant">
                  {data.studentCount} students · {data.exams.length} exam{data.exams.length === 1 ? "" : "s"} marked
                </p>
                <Button variant="primary" className="max-md:min-h-11" onClick={mark}>
                  Mark papers
                </Button>
              </div>
              <NeedsStrip items={needsItems({ answersToReview: review }, data.classId)} />
              <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
                {data.exams.map((e) => (
                  <ExamTile key={e.examKey} model={examTileModel(e)} to={`/teacher/classes/${classId}/papers/${e.examKey}`} />
                ))}
                {state === "sparse" ? <GhostExamTiles variant="sparse" onMark={mark} /> : null}
              </div>
            </div>
          )
        }}
      </QueryState>
    </div>
  )
}
