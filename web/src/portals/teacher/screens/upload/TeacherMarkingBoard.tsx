/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { useNavigate, useParams } from "react-router-dom"
import { LinkLineView } from "@/components/scan/LinkLine"
import { MarkingStates } from "@/components/scan/MarkingStates"
import { useToast } from "@/components/ui/toast"
import { useChooseStudent, useMarkingProgress, useRetryCoverRead } from "@/lib/hooks/useMarkingApi"
import { useRegradePaper } from "@/lib/hooks/useTeacherApi"
import { groupTiles, linkLine, selectMarkingView, subtitleFor, type LinkActionKind, type LinkProblem } from "@/lib/marking/viewModel"
import type { StudentOption } from "@/lib/markingTypes"
import { teacherMutationFailureMessage } from "@/lib/teacherOutcome"

/** One uploaded paper's marking board for the teacher who uploaded it, with its "Marked as" line above the questions. */
export function TeacherMarkingBoard() {
  const { paperId = "" } = useParams()
  const navigate = useNavigate()
  const { toast } = useToast()
  const live = useMarkingProgress(paperId)
  const chooseStudent = useChooseStudent()
  const retryRead = useRetryCoverRead()
  const regrade = useRegradePaper()
  const [failed, setFailed] = useState<{ problem: LinkProblem; option: StudentOption | null } | null>(null)
  const progress = live.progress

  const view = selectMarkingView({ local: null, progress, progressError: Boolean(live.error), cameBack: true })
  const line = linkLine(progress?.link, failed?.problem)

  async function choose(option: StudentOption | null) {
    const result = await chooseStudent(paperId, option, null)
    setFailed(result.ok ? null : { problem: result.problem, option })
  }

  function onAction(kind: LinkActionKind) {
    switch (kind) {
      case "leave_unlinked": return void choose(null)
      case "go_to_classes": return navigate("/teacher/classes")
      case "retry_read": return retryRead.mutate(paperId, { onError: (e) => toast({ title: "Couldn’t check the name", description: teacherMutationFailureMessage(e), variant: "error" }) })
      case "retry_save": return failed ? void choose(failed.option) : undefined
    }
  }

  return (
    <MarkingStates
      view={view}
      role="teacher"
      sub={subtitleFor(progress, "Your upload")}
      liveText=""
      title={view.kind === "complete" ? "Marked" : undefined}
      onBack={() => navigate("/teacher/upload")}
      onRetry={() => regrade.mutate(paperId, { onError: (e) => toast({ title: "Couldn’t start marking again", description: teacherMutationFailureMessage(e), variant: "error" }) })}
      retryPending={regrade.isPending}
      onRetryStatus={live.retry}
      onUploadScheme={() => navigate("/teacher/schemes")}
      completeTiles={progress ? groupTiles(progress.questions, { running: false }) : undefined}
      lead={
        line ? (
          <LinkLineView
            line={line}
            onAction={onAction}
            chooser={{ paperId, selectedId: progress?.link?.student?.studentId ?? null, onChoose: (option) => void choose(option) }}
          />
        ) : null
      }
    />
  )
}
