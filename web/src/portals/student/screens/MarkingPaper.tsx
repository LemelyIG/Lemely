/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { useLocation, useNavigate, useParams } from "react-router-dom"
import { EstimateRange } from "@/components/billing/estimate-range"
import type { ProcessingStage } from "@/components/ui/processing-state"
import { useToast } from "@/components/ui/toast"
import { MarkingStates } from "@/components/scan/MarkingStates"
import { downloadUrl } from "@/components/scan/downloadBlob"
import { getSession } from "@/lib/auth/storage"
import { billingPaths } from "@/lib/billingPaths"
import { correctionFailureMessage } from "@/lib/correctionOutcome"
import { useBillingSummary } from "@/lib/hooks/useBillingApi"
import { runCorrection } from "@/lib/hooks/useStudentApi"
import { invalidateUsage } from "@/lib/hooks/useUsageApi"
import { useMeteredGate } from "@/lib/meteredGate"
import { SCHEME_ACCEPT } from "@/lib/scanAccept"
import { useHandedThumbs } from "@/lib/scan/useHandedThumbs"
import { driveRun } from "@/lib/marking/runDriver"
import { useAttachMarkScheme, useMarkingProgress } from "@/lib/hooks/useMarkingApi"
import { fetchMarkingPdf } from "@/lib/markingApi"
import { finishedRunPath, pagesLabel, selectMarkingView, subtitleFor } from "@/lib/marking/viewModel"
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
  const handed = useHandedThumbs(paperId)
  const live = useMarkingProgress(paperId)
  const [stages, setStages] = useState<ProcessingStage[]>(STAGES)
  const [runError, setRunError] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const started = useRef(false)
  const schemeInput = useRef<HTMLInputElement>(null)
  const attachScheme = useAttachMarkScheme()
  const queryClient = useQueryClient()
  const billing = useBillingSummary()
  // The Check screen already gated this run on an estimate; this gate owns a 402 from the start
  // itself (the balance moved in between), which is the only block shown here.
  const markGate = useMeteredGate({ action: "mark_paper", paperId })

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
    // Read before the stream opens: a sign-in as someone else while this board is open must not mark into their account.
    const ownerId = getSession()?.userId
    try {
      const outcome = await driveRun({
        frames: runCorrection(paperId, ownerId),
        restartFollower: live.retry,
        onFrame: (frame) => {
          const id = stageOf(frame)
          const complete = frame.type === "marking_progress" && frame.phase === "complete"
          setStages((s) => (id ? advanceStage(s, STAGE_ORDER, id, frame.message, complete, frameProgress(frame)) : annotateActiveStage(s, frame.message ?? frame.type)))
        },
      })
      if (outcome.kind === "failed") {
        setStages((s) => failActiveStage(s, outcome.message))
        setRunError(outcome.message)
      } else if (outcome.kind === "complete") {
        navigate(`/student/result/${outcome.frame.attempt_id ?? paperId}`, { state: assembleResult(outcome.frame), replace: true })
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return // K31
      // A 402 means nothing was held and nothing ran: the notice says why and offers a retry.
      if (markGate.captureError(err)) {
        setStages(STAGES)
        return
      }
      setRunError(correctionFailureMessage(err))
    } finally {
      setRunning(false)
      invalidateUsage(queryClient)
    }
  }

  // "Try again" on the notice drops the caught block and starts the run again.
  const startGate = { ...markGate, retry: () => { markGate.retry(); void startRun() } }

  useEffect(() => {
    if (state.start && !started.current) {
      started.current = true
      navigate(".", { replace: true, state: { ...state, start: false } })
      void startRun()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const view = selectMarkingView({ local: null, progress: live.progress, progressError: Boolean(live.error), cameBack: Boolean(state.cameBack) })

  // K36: a run that finished while followed (or recovered) opens its result, by attempt id.
  useEffect(() => {
    if (view.kind === "complete" && !running) navigate(finishedRunPath(live.progress), { replace: true })
  }, [view.kind, running, live.progress, navigate])

  const active = stages.find((s) => s.status === "active")
  const liveText = runError ?? (active ? `${active.label}${active.detail ? `, ${active.detail}` : ""}` : "")
  const shownView = runError && view.kind !== "stopped" && view.kind !== "no_scheme" && view.kind !== "refused" && live.progress?.status === "failed"
    ? { kind: "stopped" as const, sent: true, tiles: [], message: runError }
    : view

  return (
    <>
    {markGate.blockSource === "start" ? (
      <div className="mx-auto w-full max-w-140 px-4 pt-4">
        <EstimateRange gate={startGate} audience="student" paths={billingPaths({ role: "student" })} managedByName={billing.data?.managedByName ?? null} subjectUnknown />
      </div>
    ) : null}
    <MarkingStates
      view={shownView}
      role="student"
      pages={handed}
      sub={subtitleFor(live.progress, state.pages ? pagesLabel(state.pages) : "Your paper")}
      liveText={liveText}
      onBack={() => navigate("/student")}
      onDownload={async () => {
        try {
          const pdf = await fetchMarkingPdf(paperId)
          downloadUrl(pdf.url, pdf.filename ?? "scan.pdf")
        } catch {
          toast({ title: "Couldn’t download the PDF", description: "Check your connection and try again.", variant: "error" })
        }
      }}
      onRetry={() => void startRun()}
      retryPending={running}
      onAddPage={() => navigate("/student/correct", { state: { fresh: true } })}
      onUploadScheme={() => schemeInput.current?.click()}
      schemePending={attachScheme.isPending}
      onChangePaper={() => navigate("/student/correct", { state: { fresh: true } })}
      onRetryStatus={live.retry}
      onScanNew={() => navigate("/student/correct", { state: { fresh: true } })}
    />
    <input
      ref={schemeInput}
      type="file"
      accept={SCHEME_ACCEPT}
      hidden
      onChange={(e) => {
        const f = e.target.files?.[0]
        e.target.value = ""
        if (!f) return
        // The scheme goes to the paper already sent, then marking restarts on it: no rescan.
        attachScheme.mutate({ paperId, file: f }, {
          onSuccess: () => void startRun(),
          onError: () => toast({ title: "Couldn’t add the mark scheme", description: "Check your connection and try again.", variant: "error" }),
        })
      }}
    />
    </>
  )
}
