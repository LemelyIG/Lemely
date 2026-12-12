/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useReducer, useRef, useState, type ReactNode } from "react"
import { useLocation, useNavigate, useNavigationType } from "react-router-dom"
import { EstimateRange } from "@/components/billing/estimate-range"
import { MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { CameraStateScreen } from "@/components/scan/CameraStateScreen"
import { CheckPaper } from "@/components/scan/CheckPaper"
import { DropVeil, useFileDragOver } from "@/components/scan/DropVeil"
import { DropZone } from "@/components/scan/DropZone"
import { FixCrop } from "@/components/scan/FixCrop"
import { InlineAlert } from "@/components/scan/InlineAlert"
import { MarkingStates } from "@/components/scan/MarkingStates"
import { PagesReady } from "@/components/scan/PagesReady"
import { toSubjectOptions, type PaperPickerProps } from "@/components/scan/PaperPicker"
import { PAGES_GRID_ID, PagesReview } from "@/components/scan/PagesReview"
import { ScannerCamera } from "@/components/scan/ScannerCamera"
import { SharedFile } from "@/components/scan/SharedFile"
import { UploadSheet } from "@/components/scan/UploadSheet"
import { btnQuiet } from "@/components/scan/styles"
import { downloadUrl } from "@/components/scan/downloadBlob"
import { useToast } from "@/components/ui/toast"
import { setHasUnsubmittedScan } from "@/lib/activeScanGuard"
import { correctionFailureMessage } from "@/lib/correctionOutcome"
import { billingPaths } from "@/lib/billingPaths"
import type { EstimateRequest } from "@/lib/billingTypes"
import { useBillingSummary } from "@/lib/hooks/useBillingApi"
import { useActiveUpload } from "@/lib/hooks/useStudentApi"
import { useProfile } from "@/lib/hooks/useMeApi"
import { useMeteredGate } from "@/lib/meteredGate"
import { usePdfThumbs } from "@/lib/scan/usePdfThumbs"
import { revokeUnlessStashed, stashThumbs } from "@/lib/scan/thumbHandoff"
import { useAttachMarkScheme, useChoosePaper, useDetectPaper, useDiscardUpload } from "@/lib/hooks/useMarkingApi"
import { useReference } from "@/lib/hooks/useReferenceApi"
import { getSession } from "@/lib/auth/storage"
import { fetchMarkingPdf, uploadStudentScan } from "@/lib/markingApi"
import { pagesLabel, selectMarkingView, shouldFollowActiveRun, type LocalSend } from "@/lib/marking/viewModel"
import type { DetectResult } from "@/lib/markingTypes"
import { enqueueUpload } from "@/lib/offline/uploadQueue"
import { shouldQueueUpload } from "@/lib/offline/queueDecision"
import { useUploadQueue } from "@/lib/offline/useUploadQueue"
import { captureReducer, initialCapture, pageCrops, pagesChanged } from "@/lib/scan/captureModel"
import { newPlaces } from "@/lib/scan/pageOrder"
import { useAutoOrder } from "@/lib/scan/pageNumbers"
import { addPagesTipDone, markAddPagesTipDone } from "@/lib/scan/addPagesTip"
import { choiceOf } from "@/lib/scan/paperChoice"
import { splitPicked } from "@/lib/scan/acceptFiles"
import { useNormalisedPages } from "@/lib/scan/useNormalisedPages"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import { flowReducer, initialFlow, replacedCopy } from "@/lib/scan/flowMachine"
import { reportClientError } from "@/lib/clientErrors"
import { photoToPage } from "@/lib/scan/photoPage"
import { useReleaseDroppedPages } from "@/lib/scan/useReleaseDroppedPages"
import { addPageTarget, cameraLostEvent, visibleStep } from "@/lib/scan/stepRules"
import { SCHEME_ACCEPT } from "@/lib/scanAccept"
import { readSharedScan } from "@/lib/sharedScan"
import { randomUuid } from "@/lib/uuid"

const SENDABLE: ReadonlySet<string> = new Set(["pages", "shared", "send_failed", "check"])
const MIXED = "Pick one PDF or a set of photos, not both."

function skippedMessage(skipped: { name: string; reason: string }[]): string | null {
  const first = skipped[0]
  return first ? `${first.name} can’t be marked: ${first.reason}.` : null
}

/*
 * Get a paper in (redesign L6, mock upload-r1/final.html). Phone opens on the camera,
 * desktop on the drop zone, and desktop never gets a camera. This screen ends at "Check
 * your paper"; marking lives on /student/correct/:paperId (MarkingPaper) so a reload or a
 * notification lands on the board. Every decision is in lib/scan/* and lib/marking/*.
 */
export function CorrectPaper() {
  const navigate = useNavigate()
  const { toast } = useToast()
  const location = useLocation()
  const fresh = Boolean((location.state as { fresh?: boolean } | null)?.fresh)
  const camera = useCameraAllowed()
  // "Upload a PDF instead" links here with ?source=file: open on the file route even on a phone.
  const wantsFile = new URLSearchParams(location.search).get("source") === "file"
  const [flow, send] = useReducer(flowReducer, undefined, () => initialFlow(camera && !wantsFile ? "camera" : "upload"))
  const [capture, dispatch] = useReducer(captureReducer, initialCapture)
  // Each page is made ready in the background as it is picked or shot, so Send has little left to wait for.
  const assembleScan = useNormalisedPages(capture.pages)
  const [cameraTapped, setCameraTapped] = useState(false)
  const [sheetOpen, setSheetOpen] = useState(false)
  const [sheetError, setSheetError] = useState<string | null>(null)
  const [scheme, setScheme] = useState<File | null>(null)
  const [local, setLocal] = useState<LocalSend | null>(null)
  const [detect, setDetect] = useState<DetectResult | null>(null)
  const [changeOpen, setChangeOpen] = useState(false)
  // Bumps when the paper was changed in place: the paper card flashes once.
  const [changedAt, setChangedAt] = useState(0)
  const [tipDone, setTipDone] = useState(addPagesTipDone)
  const schemeInput = useRef<HTMLInputElement>(null)
  const detectPaper = useDetectPaper()
  const choosePaper = useChoosePaper()
  // Naming a kept paper on a new upload is its own request: the picker's pending and error state are not its.
  const keepPaper = useChoosePaper()
  const discardUpload = useDiscardUpload()
  const attachScheme = useAttachMarkScheme()
  const active = useActiveUpload()
  const queue = useUploadQueue()
  const profile = useProfile()
  const emailVerified = profile.data?.emailVerified !== false
  // Spec §2.4: the estimate comes before the start, and starting is refused while no one can pay.
  // The run itself starts on the marking screen, which catches a 402 from the start.
  const billing = useBillingSummary()
  const markRequest: EstimateRequest | null =
    flow.step === "check" && flow.paperId ? { action: "mark_paper", paperId: flow.paperId } : null
  const markGate = useMeteredGate(markRequest)
  const dragging = useFileDragOver(!camera)
  // The student's own pages, drawn here at pick time: photos are already local urls, a PDF is rendered in the browser.
  const pdf = usePdfThumbs(flow.file ?? null)
  const pageThumbs: (string | null)[] = flow.file ? pdf.thumbs : capture.pages.map((p) => p.url)

  // The input changed to one with no camera: move the flow off the camera step, keeping the pages.
  // With nothing captured there is nothing to move: visibleStep draws the file route and the camera returns with the pointer.
  useEffect(() => {
    const lost = cameraLostEvent(camera, capture.pages.length)
    if (lost) send(lost)
  }, [camera]) // eslint-disable-line react-hooks/exhaustive-deps
  // A capture still being encoded when the pointer lost its camera lands after the effect above ran with no pages:
  // settle the reducer on the pages grid, so what Review shows is a step the reducer will let leave.
  useEffect(() => {
    if (flow.step !== "camera") return
    const lost = cameraLostEvent(camera, capture.pages.length)
    if (lost) send(lost)
  }, [camera, capture.pages.length, flow.step])
  // The input gained a camera while the flow was still at the start of the file route: the camera is the entry again.
  useEffect(() => {
    if (camera && !wantsFile) send({ type: "camera_back" })
  }, [camera]) // eslint-disable-line react-hooks/exhaustive-deps

  // Once work exists on the file route, ?source=file goes (a replace), so a tap on the active Scan tab is
  // prevented again instead of navigating to a fresh flow that would drop the picked work.
  // Not while the flow is still on its start step: the camera_back effect below would read the dropped flag as a way back to the camera.
  const navType = useNavigationType()
  const hasWork = flow.step !== "upload" && (capture.pages.length > 0 || Boolean(flow.file) || Boolean(flow.paperId))
  useEffect(() => {
    if (!wantsFile || !hasWork) return
    // Close or Back landing on the file route from the camera is a POP: leave it to the wantedFile effect, or the Close is swallowed.
    if (navType === "POP" && flow.step === "camera") return
    const params = new URLSearchParams(location.search)
    params.delete("source")
    const search = params.toString()
    navigate({ pathname: location.pathname, search: search ? `?${search}` : "" }, { replace: true, state: location.state })
  }, [wantsFile, hasWork]) // eslint-disable-line react-hooks/exhaustive-deps

  // After a pick from Photos or a PDF the sheet's opener is gone, so focus would fall to BODY: land on the pages
  // grid. A picked PDF has no grid (it goes straight to sending), so only there does <main> take it.
  const focusAfterPick = useRef(false)
  useEffect(() => {
    if (!focusAfterPick.current) return
    // The sheet's own focus return and the screen swap land at different moments: retry until focus is somewhere real.
    // A control inside the sheet is not real: while the sheet slides away it still holds focus, then drops it to BODY.
    let tries = 0
    const id = setInterval(() => {
      const active = document.activeElement
      tries += 1
      if (!active || active === document.body || active.closest('[role="dialog"]')) (document.getElementById(PAGES_GRID_ID) ?? document.getElementById(MAIN_CONTENT_ID))?.focus({ preventScroll: true })
      else focusAfterPick.current = false
      if (!focusAfterPick.current || tries >= 12) {
        focusAfterPick.current = false
        clearInterval(id)
      }
    }, 100)
    return () => clearInterval(id)
  }, [flow.step])

  // Scan in the tab bar after "Upload a PDF instead" (?source=file) opens the camera again.
  const wantedFile = useRef(wantsFile)
  const shotGen = useRef(0)
  useEffect(() => {
    if (wantedFile.current === wantsFile) return
    wantedFile.current = wantsFile
    if (camera && !wantsFile) send({ type: "camera_back" })
    // Back or Close from the camera onto the file route: the camera stops and "Add your paper" returns, pages kept.
    // A shot still encoding is dropped: this owner outlives the camera, and the pointer-flip path never comes through here.
    if (wantsFile && flow.step === "camera") {
      shotGen.current += 1
      send({ type: "open_upload" })
    }
  }, [wantsFile, camera]) // eslint-disable-line react-hooks/exhaustive-deps

  // K34: a run already going → follow it on the board, never re-POST. A lost run is not going: staying here lets the student scan again.
  useEffect(() => {
    const run = active.data
    if (shouldFollowActiveRun(run, fresh) && run) {
      navigate(`/student/correct/${run.paperId}`, { replace: true, state: { cameBack: true } })
    }
  }, [active.data, navigate, fresh])

  // K20: a shared or launched file, read once (readSharedScan deletes what it reads).
  const sharedRead = useRef(false)
  useEffect(() => {
    if (sharedRead.current) return
    sharedRead.current = true
    readSharedScan().then((file) => { if (file) send({ type: "shared", file }) }).catch(() => undefined)
  }, [])

  // The paper was saved on this phone. Once the queue has sent it, leave for the dashboard.
  const sawQueued = useRef(false)
  useEffect(() => {
    if (flow.step !== "saved_offline") return
    if (queue.entries.length > 0) sawQueued.current = true
    else if (sawQueued.current) navigate("/student", { replace: true })
  }, [flow.step, queue.entries.length, navigate])

  // K21: reload guard while something is captured or chosen and not yet sent.
  // Saved on the phone counts as safe: the queue owns it now.
  // Pages changed since they went up (a page added, moved or re-cropped) are unsent too, even with a paper kept.
  const unsent = ((capture.pages.length > 0 || Boolean(flow.file)) && (!flow.paperId || pagesChanged(capture)) && flow.step !== "saved_offline") || flow.step === "sending"
  useEffect(() => {
    setHasUnsubmittedScan(unsent)
    return () => setHasUnsubmittedScan(false)
  }, [unsent])

  // Revoke page URLs on leave (K13).
  const pagesRef = useRef(capture.pages)
  pagesRef.current = capture.pages
  useEffect(() => () => pagesRef.current.forEach((p) => { revokeUnlessStashed(p.url); revokeUnlessStashed(p.originalUrl) }), [])
  // The screen going away (Back to another screen, a link, sign-out) drops a shot still encoding: it would land in a
  // reducer nobody reads and leave its image URLs alive after the revoke above has run. A camera unmounting alone
  // (the pointer flip) never reaches this, so that page is kept.
  useEffect(() => () => { shotGen.current += 1 }, [])
  // A page that leaves the stack (Remove, Delete, a retake, a re-crop) frees its previews.
  useReleaseDroppedPages(capture.pages, revokeUnlessStashed)
  // Pages added to a scan are put in order by the number printed on them, once a reader for those numbers is installed.
  useAutoOrder(capture, dispatch, flow.step === "pages")

  async function buildScan(): Promise<File> {
    if (flow.file) return flow.file
    return assembleScan("scan.pdf")
  }

  // One send at a time, and only from a step the reducer lets leave: a second Next, or one drawn from a
  // derived screen, must not POST what the reducer would reject.
  const sending = useRef(false)
  async function sendPaper(): Promise<void> {
    if (sending.current || !(flow.step === "sending" || SENDABLE.has(flow.step))) return
    sending.current = true
    try {
      await sendPaperOnce()
    } finally {
      sending.current = false
    }
  }

  async function sendPaperOnce(): Promise<void> {
    const markScheme = scheme
    // The paper the student already has on the check screen (found, or chosen by them) goes with the new scan.
    const keptPaper = detect?.paper ?? null
    // The copy this send replaces: pages were added after the first send, and that scan is not marked.
    const replaced = replacedCopy(flow)
    send({ type: "send" })
    const pages = flow.file ? null : capture.pages.length
    setLocal({ phase: "sending", loaded: 0, total: undefined, pages })
    let scan: File
    try {
      scan = await buildScan()
    } catch {
      setLocal(null)
      send({ type: "send_failed", message: "Could not put your pages into one PDF. Try again, or remove the last page." })
      return
    }
    const idempotencyKey = randomUuid()
    // Read before the upload starts: a sign-out mid-upload must not hand the paper to the next user.
    const ownerId = getSession()?.userId
    try {
      const { paperId } = await uploadStudentScan(scan, {
        markScheme,
        crops: pageCrops(capture),
        idempotencyKey,
        ownerId,
        onProgress: (p) => setLocal({ phase: "sending", loaded: p.loaded, total: p.total, pages }),
      })
      setLocal(null)
      send({ type: "sent", paperId })
      dispatch({ type: "sent" })
      setDetect(null)
      // Only after the new copy is saved: a failed or queued send leaves the first one as the only scan.
      // A failure is logged and shown to no one: the new copy is saved, and the old one stays as it did before.
      if (replaced && replaced !== paperId) discardUpload.mutate(replaced, { onError: (error) => reportClientError({ error, kind: "rejection" }) })
      // Detection needs a verified email (403 otherwise), so an unverified student is not sent to a failure.
      if (emailVerified) {
        const detectAgain = () => detectPaper.mutate(paperId, { onSuccess: setDetect })
        // A kept paper is named again, not read again: it costs nothing, and a choice the student made stays theirs.
        if (keptPaper) keepPaper.mutate({ paperId, choice: choiceOf(keptPaper) }, { onSuccess: setDetect, onError: detectAgain })
        else detectAgain()
      }
    } catch (err) {
      if (ownerId && shouldQueueUpload(err)) {
        const savedAt = Date.now()
        try {
          await enqueueUpload({ ownerId, id: randomUuid(), idempotencyKey, scan, scanName: scan.name, markScheme, createdAt: savedAt, pages: pages ?? undefined, title: scan.name })
        } catch {
          setLocal(null)
          send({ type: "send_failed", message: "Couldn’t save your paper on this device. Free some space and try again." })
          return
        }
        queue.retry()
        setLocal({ phase: "saved_offline", savedAt, pages, title: scan.name })
        send({ type: "queued_offline", savedAt })
        return
      }
      setLocal(null)
      send({ type: "send_failed", message: correctionFailureMessage(err) })
    }
  }

  async function onPhotos(picked: File[]) {
    setSheetError(null)
    if (picked.some((f) => f.type === "application/pdf")) return setSheetError(MIXED)
    const { usable: files, skipped } = splitPicked(picked)
    if (files.length === 0) return setSheetError(skippedMessage(skipped))
    // The screen going away while a photo is read leaves its url with no owner: free it and read no more.
    const readAt = shotGen.current
    for (const file of files) {
      const page = await photoToPage(file)
      if (readAt !== shotGen.current) { URL.revokeObjectURL(page.url); URL.revokeObjectURL(page.originalUrl); return }
      dispatch({ type: "captured", page })
    }
    setSheetOpen(false)
    focusAfterPick.current = true
    send({ type: "photos_chosen" })
  }

  function onFiles(picked: File[]) {
    setSheetError(null)
    const { usable: files, skipped } = splitPicked(picked)
    if (files.length === 0) return setSheetError(skippedMessage(skipped))
    const pdfs = files.filter((f) => f.type === "application/pdf")
    if (pdfs.length > 1) return setSheetError("One paper at a time: pick a single PDF.")
    if (pdfs.length > 0 && pdfs.length !== files.length) return setSheetError(MIXED)
    if (pdfs.length > 0 && flow.step === "pages") return setSheetError("Add photos here, or go back to start from a PDF.")
    if (pdfs.length > 0) {
      setSheetOpen(false)
      focusAfterPick.current = true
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
    try {
      const pdf = await fetchMarkingPdf(flow.paperId)
      downloadUrl(pdf.url, pdf.filename ?? "scan.pdf")
    } catch {
      toast({ title: "Couldn’t download the PDF", description: "Check your connection and try again.", variant: "error" })
    }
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

  const reference = useReference()
  const pickPaper = detect?.paper
  const kept = flow.file ? pdf.total : capture.pages.length
  const picker: PaperPickerProps | null = flow.paperId
    ? {
        subjects: toSubjectOptions(reference.data?.subjects),
        loading: reference.isPending,
        onRetry: () => void reference.refetch(),
        initial: pickPaper ? choiceOf(pickPaper) : null,
        pending: choosePaper.isPending,
        error: choosePaper.error ? correctionFailureMessage(choosePaper.error) : null,
        onChosen: (choice) => {
          const paperId = flow.paperId
          if (!paperId) return
          choosePaper.mutate({ paperId, choice }, { onSuccess: (r) => { setDetect(r); setChangeOpen(false); setChangedAt((n) => n + 1); toast({ title: "Paper changed", description: `Your ${kept} ${kept === 1 ? "page is" : "pages are"} kept.` }) } })
        },
        onCancel: () => { setChangeOpen(false); toast({ title: "Nothing changed", description: `Your ${kept} ${kept === 1 ? "page is" : "pages are"} kept.` }) },
      }
    : null

  let screen: ReactNode
  // A device with no camera never reaches the camera step, whatever the flow asked for; pages
  // already captured stay in view when the pointer changes mid-scan.
  const step = visibleStep(flow.step, camera, capture.pages.length)
  switch (step) {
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
          onClose={() => (window.history.state?.idx > 0 ? navigate(-1) : navigate("/student", { replace: true }))}
          onOpenUploadSheet={() => setSheetOpen(true)}
          shotGen={shotGen}
        />
      )
      break
    case "upload":
      screen = (
        <div className="grid gap-5 px-4 py-6 tablet:px-9 tablet:py-7">
          {statusAlert}
          {flow.paperId ? <button type="button" className={`${btnQuiet} justify-self-start`} onClick={() => send({ type: "back" })}>Back to my paper</button> : null}
          <PagesReady count={capture.pages.length} onReview={() => send({ type: "photos_chosen" })} />
          <DropZone role="student" onFiles={onFiles} onPickScheme={() => schemeInput.current?.click()} schemeName={scheme?.name ?? null} error={sheetError} />
        </div>
      )
      break
    case "pages":
      screen = (
        <PagesReview
          capture={capture}
          onBack={() => send({ type: "back" })}
          onEdit={(pageId) => send({ type: "edit_crop", pageId })}
          onAddPage={() => {
            send({ type: "append" })
            if (addPageTarget(camera) === "camera") send({ type: "add_page" })
            else setSheetOpen(true)
          }}
          onRemove={(id) => dispatch({ type: "remove", id })}
          onMove={(id, to) => dispatch({ type: "move", id, to })}
          onSort={() => dispatch({ type: "sort" })}
          onUnsort={() => dispatch({ type: "unsort" })}
          onPlace={(id, page) => dispatch({ type: "place", id, page })}
          expectedPages={detect?.paper?.expectedPages ?? null}
          tip={flow.added && !tipDone ? { role: "student", onDone: () => { markAddPagesTipDone(); setTipDone(true) } } : null}
          // Nothing changed since the pages went up: the paper checked a moment ago is still the one.
          onNext={() => (flow.paperId && !pagesChanged(capture) ? send({ type: "recheck" }) : void sendPaper())}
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
          sub={flow.file ? flow.file.name : pagesLabel(capture.pages.length)}
          liveText={flow.step === "sending" ? "Sending your paper" : ""}
          onBack={flow.step === "sending" ? undefined : flow.step === "saved_offline" ? () => navigate("/student") : () => send({ type: "back" })}
          onRetry={() => void sendPaper()}
          pages={pageThumbs}
          onCheckPages={capture.pages.length > 0 ? () => send({ type: "back" }) : undefined}
          onTryNow={queue.retry}
        />
      )
      break
    case "check":
      screen = (
        <CheckPaper
          detect={detect}
          detecting={detectPaper.isPending || keepPaper.isPending}
          detectFailed={detectPaper.isError}
          detectError={detectPaper.error}
          billingPaths={billingPaths({ role: "student" })}
          managedByName={billing.data?.managedByName ?? null}
          onRetryDetect={() => { if (flow.paperId) { markGate.retry(); detectPaper.mutate(flow.paperId, { onSuccess: setDetect }) } }}
          pageCount={flow.file ? pdf.total : capture.pages.length}
          thumbs={pageThumbs.filter((u): u is string => u !== null)}
          fresh={flow.file ? [] : newPlaces(capture)}
          paperFlash={changedAt}
          picker={changeOpen ? picker : null}
          onReviewOrder={flow.file ? undefined : () => { focusAfterPick.current = true; send({ type: "back" }) }}
          emailVerified={emailVerified}
          starting={false}
          schemePending={attachScheme.isPending}
          estimate={<EstimateRange gate={markGate} audience="student" paths={billingPaths({ role: "student" })} managedByName={billing.data?.managedByName ?? null} subjectUnknown />}
          blocked={markGate.block !== null}
          onConfirm={() => {
            if (flow.paperId) stashThumbs(flow.paperId, pageThumbs)
            navigate(`/student/correct/${flow.paperId}`, { state: { start: true, pages: (flow.file ? pdf.total : capture.pages.length) || null } })
          }}
          onChange={() => { choosePaper.reset(); setChangeOpen(true) }}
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
      {step === "upload" || step === "pages" ? <DropVeil show={dragging} onDropFiles={onFiles} /> : null}
      {sheet}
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
          // A scheme picked on Check goes to the upload already there: no second upload,
          // no second detection, and a paper the student changed stays changed.
          if (flow.step === "check" && flow.paperId) {
            attachScheme.mutate({ paperId: flow.paperId, file: f }, {
              onSuccess: (r) => { setDetect(r); toast({ title: "Mark scheme added", description: "Your pages are kept." }) },
              onError: () => toast({ title: "Couldn’t add the mark scheme", description: "Check your connection and try again.", variant: "error" }),
            })
          }
        }}
      />
    </div>
  )
}
