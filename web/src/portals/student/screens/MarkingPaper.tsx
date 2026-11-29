/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { useLocation, useNavigate, useParams } from "react-router-dom"
import type { ProcessingStage } from "@/components/ui/processing-state"
import { useToast } from "@/components/ui/toast"
import { MarkingStates } from "@/components/scan/MarkingStates"
import { downloadUrl } from "@/components/scan/downloadBlob"
import { correctionFailureMessage } from "@/lib/correctionOutcome"
import { runCorrection } from "@/lib/hooks/useStudentApi"
import { whenAdmitted } from "@/lib/marking/admittedRun"
import { useMarkingProgress } from "@/lib/hooks/useMarkingApi"
import { fetchMarkingPdf } from "@/lib/markingApi"
import { pagesLabel, selectMarkingView, subtitleFor } from "@/lib/marking/viewModel"
import { advanceStage, annotateActiveStage, failActiveStage, frameProgress } from "@/lib/pipelineStages"
import type { QuestionResult, Result, StudentCorrectFrame } from "@/lib/studentTypes"

const STAGE_ORDER = ["extract", "scheme", "mark"] as const
const STAGES: ProcessingStage[] = [
  { id: "extract", label: "Reading your answers", status: "pending" },
  { id: "scheme", label: "Fetching the mark scheme", status: "pending" },
  { id: "mark", label: "Marking your questions", status: "pending" },
]
function stageOf(frame: StudentCorrectFrame): (typeof STAGE_ORDER)[number] | null {
  if (frame.type === "extraction_progress" || frame.type === "extraction_dequeued") return "extract"
  if (frame.type === "mark_scheme_progress") return "scheme"
  if (frame.type === "marking_progress") return "mark"
  return null
}

/** K29: the complete frame carries the whole result; PaperResult renders it with no second GET. */
function assembleResult(frame: StudentCorrectFrame): Result & { questions: QuestionResult[] } {
  return {
    code: frame.code ?? "", paper: frame.paper ?? "", session: frame.session ?? "", markerLabel: "",
    headline: "", summary: "", awarded: frame.awarded ?? 0, max: frame.max_marks ?? 0, pct: frame.pct ?? 0,
    grade: frame.grade ?? "", boundaryYear: frame.boundary_year ?? "", railLeft: frame.rail_left ?? 0,
    railFoot: frame.rail_foot ?? "", railNote: "", theory: [], integrity: [], provenance: "",
    attemptId: frame.attempt_id ?? null, questions: frame.questions ?? [],
  }
}

export function MarkingPaper() {
  const { paperId = "" } = useParams()
  const navigate = useNavigate()
  const { toast } = useToast()
  const location = useLocation()
  const state = (location.state ?? {}) as { start?: boolean; cameBack?: boolean; pages?: number | null }
  const live = useMarkingProgress(paperId)
  const [stages, setStages] = useState<ProcessingStage[]>(STAGES)
  const [runError, setRunError] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const started = useRef(false)

  /*
   * The POST /student/correct stream drives the run (it keeps CPU on the Cloud Run
   * instance doing the work). Its frames feed only the screen-reader announcer and the
   * K29 hand-off; the board reads persisted progress. A stream that ends without a
   * result is not a failure any more (K28): progress keeps being followed.
   */
  async function startRun(): Promise<void> {
    setRunning(true)
    setRunError(null)
    setStages(STAGES)
    try {
      // The follower restarts only once the server admitted the run: before that, the
      // newest snapshot is the previous run's "failed", which would end the follow.
      for await (const frame of whenAdmitted(runCorrection(paperId), live.retry)) {
        if (frame.type === "warning" || frame.type === "error") {
          const message = frame.message ?? "The marking pipeline stopped and didn't report a reason."
          setStages((s) => failActiveStage(s, message))
          setRunError(message)
          live.retry()
          return
        }
        const id = stageOf(frame)
        const complete = frame.type === "marking_progress" && frame.phase === "complete"
        setStages((s) => (id ? advanceStage(s, STAGE_ORDER, id, frame.message, complete, frameProgress(frame)) : annotateActiveStage(s, frame.message ?? frame.type)))
        if (complete) {
          navigate(`/student/result/${paperId}`, { state: assembleResult(frame), replace: true })
          return
        }
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return // K31
      setRunError(correctionFailureMessage(err))
    } finally {
      setRunning(false)
    }
  }

  useEffect(() => {
    if (state.start && !started.current) {
      started.current = true
      navigate(".", { replace: true, state: { ...state, start: false } })
      void startRun()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const view = selectMarkingView({ local: null, progress: live.progress, progressError: Boolean(live.error), cameBack: Boolean(state.cameBack) })

  // K36: a run that finished while followed (or recovered) opens its result.
  useEffect(() => {
    if (view.kind === "complete" && !running) navigate(`/student/result/${paperId}`, { replace: true })
  }, [view.kind, running, paperId, navigate])

  const active = stages.find((s) => s.status === "active")
  const liveText = runError ?? (active ? `${active.label}${active.detail ? `, ${active.detail}` : ""}` : "")
  const shownView = runError && view.kind !== "stopped" && view.kind !== "no_scheme" && live.progress?.status === "failed"
    ? { kind: "stopped" as const, sent: true, tiles: [], message: runError }
    : view

  return (
    <MarkingStates
      view={shownView}
      role="student"
      sub={subtitleFor(live.progress, state.pages ? pagesLabel(state.pages) : "Your paper")}
      liveText={liveText}
      onBack={() => navigate("/student")}
      onDownload={async () => {
        try {
          downloadUrl(await fetchMarkingPdf(paperId), "scan.pdf")
        } catch {
          toast({ title: "Couldn’t download the PDF", description: "Check your connection and try again.", variant: "error" })
        }
      }}
      onRetry={() => void startRun()}
      retryPending={running}
      onAddPage={() => navigate("/student/correct", { state: { fresh: true } })}
      onUploadScheme={() => navigate("/student/correct", { state: { fresh: true } })}
      onChangePaper={() => navigate("/student/correct", { state: { fresh: true } })}
      onRetryStatus={live.retry}
      onScanNew={() => navigate("/student/correct", { state: { fresh: true } })}
    />
  )
}
