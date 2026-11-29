/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useReducer, useRef, useState, type ReactNode } from "react"
import { useNavigate } from "react-router-dom"
import { CameraStateScreen } from "@/components/scan/CameraStateScreen"
import { ChangePaperSheet } from "@/components/scan/ChangePaperSheet"
import { CheckPaper } from "@/components/scan/CheckPaper"
import { DropVeil, useFileDragOver } from "@/components/scan/DropVeil"
import { DropZone } from "@/components/scan/DropZone"
import { FixCrop } from "@/components/scan/FixCrop"
import { InlineAlert } from "@/components/scan/InlineAlert"
import { MarkingStates } from "@/components/scan/MarkingStates"
import { PagesReview } from "@/components/scan/PagesReview"
import { ScannerCamera } from "@/components/scan/ScannerCamera"
import { SharedFile } from "@/components/scan/SharedFile"
import { UploadSheet } from "@/components/scan/UploadSheet"
import { downloadUrl } from "@/components/scan/downloadBlob"
import { setHasUnsubmittedScan } from "@/lib/activeScanGuard"
import { correctionFailureMessage } from "@/lib/correctionOutcome"
import { useActiveUpload } from "@/lib/hooks/useStudentApi"
import { useProfile } from "@/lib/hooks/useMeApi"
import { useChoosePaper, useDetectPaper } from "@/lib/hooks/useMarkingApi"
import { useReference } from "@/lib/hooks/useReferenceApi"
import { getSession } from "@/lib/auth/storage"
import { fetchMarkingPdf, uploadStudentScan } from "@/lib/markingApi"
import { selectMarkingView, type LocalSend } from "@/lib/marking/viewModel"
import type { DetectResult, PaperChoice } from "@/lib/markingTypes"
import { enqueueUpload } from "@/lib/offline/uploadQueue"
import { shouldQueueUpload } from "@/lib/offline/queueDecision"
import { useUploadQueue } from "@/lib/offline/useUploadQueue"
import { captureReducer, initialCapture, pageCrops } from "@/lib/scan/captureModel"
import { entryMode } from "@/lib/scan/entryMode"
import { flowReducer, initialFlow } from "@/lib/scan/flowMachine"
import { SCHEME_ACCEPT } from "@/lib/scanAccept"
import { readSharedScan } from "@/lib/sharedScan"
import { randomUuid } from "@/lib/uuid"

const MIXED = "Pick one PDF or a set of photos, not both."

/*
 * Get a paper in (redesign L6, mock upload-r1/final.html). Phone opens on the camera,
 * desktop on the drop zone, and desktop never gets a camera. This screen ends at "Check
 * your paper"; marking lives on /student/correct/:paperId (MarkingPaper) so a reload or a
 * notification lands on the board. Every decision is in lib/scan/* and lib/marking/*.
 */
export function CorrectPaper() {
  const navigate = useNavigate()
  const [flow, send] = useReducer(flowReducer, undefined, () => initialFlow(entryMode(window.matchMedia?.bind(window))))
  const [capture, dispatch] = useReducer(captureReducer, initialCapture)
  const [cameraTapped, setCameraTapped] = useState(false)
  const [sheetOpen, setSheetOpen] = useState(false)
  const [sheetError, setSheetError] = useState<string | null>(null)
  const [scheme, setScheme] = useState<File | null>(null)
  const [local, setLocal] = useState<LocalSend | null>(null)
  const [detect, setDetect] = useState<DetectResult | null>(null)
  const [changeOpen, setChangeOpen] = useState(false)
  const schemeInput = useRef<HTMLInputElement>(null)
  const detectPaper = useDetectPaper()
  const choosePaper = useChoosePaper()
  const active = useActiveUpload()
  const queue = useUploadQueue()
  const profile = useProfile()
  const emailVerified = profile.data?.emailVerified !== false
  const dragging = useFileDragOver(flow.entry === "upload")

  // K34: a run already going → follow it on the board, never re-POST.
  useEffect(() => {
    const run = active.data
    if (run && (run.status === "processing" || run.status === "failed")) {
      navigate(`/student/correct/${run.paperId}`, { replace: true, state: { cameBack: true } })
    }
  }, [active.data, navigate])

  // K20: a shared or launched file, read once (readSharedScan deletes what it reads).
  const sharedRead = useRef(false)
  useEffect(() => {
    if (sharedRead.current) return
    sharedRead.current = true
    readSharedScan().then((file) => { if (file) send({ type: "shared", file }) }).catch(() => undefined)
  }, [])

  // K21: reload guard while something is captured or chosen and not yet sent.
  const unsent = (capture.pages.length > 0 || Boolean(flow.file)) && !flow.paperId
  useEffect(() => {
    setHasUnsubmittedScan(unsent)
    return () => setHasUnsubmittedScan(false)
  }, [unsent])

  // Revoke page URLs on leave (K13).
  const pagesRef = useRef(capture.pages)
  pagesRef.current = capture.pages
  useEffect(() => () => pagesRef.current.forEach((p) => { URL.revokeObjectURL(p.url); URL.revokeObjectURL(p.originalUrl) }), [])

  async function buildScan(): Promise<File> {
    if (flow.file) return flow.file
    const { assemblePagesToPdf } = await import("@/lib/pdf/assemblePages")
    const blobs = await Promise.all(capture.pages.map((p) => fetch(p.url).then((r) => r.blob())))
    return assemblePagesToPdf(blobs, { filename: "scan.pdf" })
  }

  async function sendPaper(): Promise<void> {
    send({ type: "send" })
    const pages = flow.file ? null : capture.pages.length
    setLocal({ phase: "sending", loaded: 0, total: undefined, pages })
    let scan: File
    try {
      scan = await buildScan()
    } catch {
      setLocal(null)
      send({ type: "send_failed", message: "Could not assemble the scanned pages into a PDF. Try retaking the last page." })
      return
    }
    const idempotencyKey = randomUuid()
    // Read before the upload starts: a sign-out mid-upload must not hand the paper to the next user.
    const ownerId = getSession()?.userId
    try {
      const { paperId } = await uploadStudentScan(scan, {
        markScheme: scheme,
        crops: pageCrops(capture),
        idempotencyKey,
        onProgress: (p) => setLocal({ phase: "sending", loaded: p.loaded, total: p.total, pages }),
      })
      setLocal(null)
      send({ type: "sent", paperId })
      setDetect(null)
      detectPaper.mutate(paperId, { onSuccess: setDetect })
    } catch (err) {
      if (ownerId && shouldQueueUpload(err)) {
        const savedAt = Date.now()
        await enqueueUpload({ ownerId, id: randomUuid(), idempotencyKey, scan, scanName: scan.name, markScheme: scheme, createdAt: savedAt, pages: pages ?? undefined, title: scan.name })
        queue.retry()
        setLocal({ phase: "saved_offline", savedAt, pages, title: scan.name })
        send({ type: "queued_offline", savedAt })
        return
      }
      setLocal(null)
      send({ type: "send_failed", message: correctionFailureMessage(err) })
    }
  }

  async function onPhotos(files: File[]) {
    setSheetError(null)
    if (files.some((f) => f.type === "application/pdf")) return setSheetError(MIXED)
    for (const file of files) {
      const url = URL.createObjectURL(file)
      const img = new Image()
      img.src = url
      await img.decode().catch(() => undefined)
      dispatch({ type: "captured", page: { id: randomUuid(), url, originalUrl: url, sourceWidth: img.naturalWidth, sourceHeight: img.naturalHeight, quad: null, issue: null, edge: null, crop: null } })
    }
    setSheetOpen(false)
    send({ type: "photos_chosen" })
  }

  function onFiles(files: File[]) {
    setSheetError(null)
    const pdfs = files.filter((f) => f.type === "application/pdf")
    if (pdfs.length > 0 && pdfs.length !== files.length) return setSheetError(MIXED)
    if (pdfs.length > 0) {
      setSheetOpen(false)
      send({ type: "pdf_chosen", file: pdfs[0] })
      return
    }
    void onPhotos(files)
  }

  // Sending a picked PDF starts as soon as the step flips.
  useEffect(() => {
    if (flow.step === "sending" && flow.file && !local) void sendPaper()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flow.step, flow.file])

  async function downloadServerPdf() {
    if (!flow.paperId) return
    downloadUrl(await fetchMarkingPdf(flow.paperId), "scan.pdf")
  }

  const editing = flow.step === "crop" ? capture.pages.find((p) => p.id === flow.pageId) : undefined
  const statusAlert = active.isError ? (
    <InlineAlert action={{ label: "Try again", onClick: () => void active.refetch() }}>Couldn’t check for a paper already being marked.</InlineAlert>
  ) : null

  const sheet = (
    <UploadSheet
      open={sheetOpen}
      onOpenChange={setSheetOpen}
      role="student"
      onPhotos={(f) => void onPhotos(f)}
      onPdf={(f) => onFiles([f])}
      onScheme={setScheme}
      schemeName={scheme?.name ?? null}
      error={sheetError}
    />
  )

  let screen: ReactNode
  switch (flow.step) {
    case "camera":
      screen = statusAlert && !cameraTapped ? (
        <div className="grid gap-4 px-4 pt-4">
          {statusAlert}
          <CameraStateScreen kind="tap" embedded onPrimary={() => setCameraTapped(true)} onUpload={() => setSheetOpen(true)} />
        </div>
      ) : (
        <ScannerCamera
          capture={capture}
          dispatch={dispatch}
          autoStart={cameraTapped}
          onDone={() => send({ type: "capture_done" })}
          onClose={() => navigate(-1)}
          onOpenUploadSheet={() => setSheetOpen(true)}
        />
      )
      break
    case "upload":
      screen = (
        <div className="grid gap-5 px-4 py-6 tablet:px-9 tablet:py-7">
          {statusAlert}
          <DropZone role="student" onFiles={onFiles} onPickScheme={() => schemeInput.current?.click()} schemeName={scheme?.name ?? null} error={sheetError} />
          <DropVeil show={dragging} onDropFiles={onFiles} />
        </div>
      )
      break
    case "pages":
      screen = (
        <PagesReview
          capture={capture}
          onBack={() => send({ type: "back" })}
          onEdit={(pageId) => send({ type: "edit_crop", pageId })}
          onAddPage={() => (flow.entry === "camera" ? send({ type: "add_page" }) : setSheetOpen(true))}
          onNext={() => void sendPaper()}
        />
      )
      break
    case "crop":
      screen = editing ? (
        <FixCrop
          page={editing}
          pageNo={capture.pages.indexOf(editing) + 1}
          onBack={() => send({ type: "crop_closed" })}
          onSave={(crop, url) => { dispatch({ type: "crop_saved", id: editing.id, crop, url }); send({ type: "crop_closed" }) }}
          onRetake={() => { dispatch({ type: "retake", id: editing.id }); send({ type: "add_page" }) }}
          onDelete={() => { dispatch({ type: "remove", id: editing.id }); send({ type: "crop_closed" }) }}
        />
      ) : null
      break
    case "shared":
      screen = flow.file ? <SharedFile file={flow.file} onCheck={() => void sendPaper()} onCancel={() => send({ type: "back" })} /> : null
      break
    case "sending":
    case "saved_offline":
    case "send_failed":
      screen = (
        <MarkingStates
          view={selectMarkingView({ local: flow.step === "send_failed" ? { phase: "send_failed", message: flow.error ?? "" } : local, progress: undefined, progressError: false, cameBack: false })}
          role="student"
          sub={flow.file ? flow.file.name : `${capture.pages.length} pages`}
          liveText={flow.step === "sending" ? "Sending your paper" : ""}
          onBack={() => send({ type: "back" })}
          onRetry={() => void sendPaper()}
          onCheckPages={capture.pages.length > 0 ? () => send({ type: "back" }) : undefined}
          onTryNow={queue.retry}
        />
      )
      break
    case "check":
      screen = (
        <CheckPaper
          detect={detect}
          detecting={detectPaper.isPending}
          detectFailed={detectPaper.isError}
          pageCount={flow.file ? null : capture.pages.length}
          thumbs={capture.pages.map((p) => p.url)}
          emailVerified={emailVerified}
          starting={false}
          onConfirm={() => navigate(`/student/correct/${flow.paperId}`, { state: { start: true, pages: capture.pages.length || null } })}
          onChange={() => setChangeOpen(true)}
          onUploadScheme={() => schemeInput.current?.click()}
          onBack={() => send({ type: "back" })}
          onDownload={() => void downloadServerPdf()}
        />
      )
      break
  }

  return (
    <div className={dragging ? "relative" : undefined}>
      {screen}
      {sheet}
      <ChangePaperSheetHost open={changeOpen} onOpenChange={setChangeOpen} paperId={flow.paperId} detect={detect} onResult={setDetect} choose={choosePaper} />
            <input
        ref={schemeInput}
        id="scheme-file"
        type="file"
        accept={SCHEME_ACCEPT}
        hidden
        onChange={(e) => {
          const f = e.target.files?.[0]
          e.target.value = ""
          if (!f) return
          setScheme(f)
          // A scheme picked after upload re-sends the paper with it (the server stores
          // schemes beside the scan at upload time only).
          if (flow.step === "check") void sendPaper()
        }}
      />
    </div>
  )
}

function ChangePaperSheetHost({ open, onOpenChange, paperId, detect, onResult, choose }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  paperId: string | undefined
  detect: DetectResult | null
  onResult: (r: DetectResult) => void
  choose: ReturnType<typeof useChoosePaper>
}) {
  const reference = useReference()
  const subjects = (reference.data?.subjects ?? []).map((s) => ({ code: s.code, name: s.name, papers: s.papers.map((p) => ({ number: p.number })) }))
  const p = detect?.paper
  const initial: PaperChoice | null = p
    ? { subjectCode: p.subjectCode, paperNumber: p.paperNumber, variant: p.variant, sessionMonth: p.sessionMonth as PaperChoice["sessionMonth"], sessionYear: p.sessionYear }
    : null
  if (!paperId) return null
  return (
    <ChangePaperSheet
      key={paperId + String(open)}
      open={open}
      onOpenChange={onOpenChange}
      subjects={subjects}
      initial={initial}
      loading={reference.isPending}
      onRetry={() => void reference.refetch()}
      pending={choose.isPending}
      error={choose.error ? correctionFailureMessage(choose.error) : null}
      onChosen={(choice) => choose.mutate({ paperId, choice }, { onSuccess: (r) => { onResult(r); onOpenChange(false) } })}
    />
  )
}
