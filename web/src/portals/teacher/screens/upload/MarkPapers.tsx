/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useReducer, useRef, useState, type ReactNode } from "react"
import { useLocation, useNavigate } from "react-router-dom"
import { DropVeil, useFileDragOver } from "@/components/scan/DropVeil"
import { DropZone } from "@/components/scan/DropZone"
import { FixCrop } from "@/components/scan/FixCrop"
import { PagesReady } from "@/components/scan/PagesReady"
import { PagesReview } from "@/components/scan/PagesReview"
import { ReceivedFiles, type ReceivedFile } from "@/components/scan/ReceivedFiles"
import { RecentUploads, type RecentRow } from "@/components/scan/RecentUploads"
import { ScannerCamera } from "@/components/scan/ScannerCamera"
import { btnPrimary } from "@/components/scan/styles"
import { PageHeading } from "@/components/ui/page-heading"
import { MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { useToast } from "@/components/ui/toast"
import { setHasUnsubmittedScan } from "@/lib/activeScanGuard"
import { useRegradePaper } from "@/lib/hooks/useTeacherApi"
import { markingKeys, useRecentUploads } from "@/lib/hooks/useMarkingApi"
import { uploadTeacherScan } from "@/lib/markingApi"
import { recentRowFromUpload } from "@/lib/marking/viewModel"
import { captureReducer, initialCapture, pageCrops } from "@/lib/scan/captureModel"
import { skipReason, splitPicked } from "@/lib/scan/acceptFiles"
import { firstPageThumb } from "@/lib/scan/pdfThumbs"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import { photoToPage } from "@/lib/scan/photoPage"
import { useReleaseDroppedPages } from "@/lib/scan/useReleaseDroppedPages"
import { addPageTarget, teacherStep } from "@/lib/scan/stepRules"
import { readSharedScan } from "@/lib/sharedScan"
import { IMAGE_ACCEPT, SCAN_ACCEPT, SCHEME_ACCEPT } from "@/lib/scanAccept"
import { teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import { randomUuid } from "@/lib/uuid"
import { useQueryClient } from "@tanstack/react-query"
import { Camera } from "@phosphor-icons/react"

export function MarkPapers() {
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const { toast } = useToast()
  const camera = useCameraAllowed()
  const mode = camera ? "camera" : "upload"
  const [received, setReceived] = useState<ReceivedFile[]>([])
  const [failedRows, setFailedRows] = useState<{ row: RecentRow; file: File }[]>([])
  const [scheme, setScheme] = useState<File | null>(null)
  const [phoneStep, setPhoneStep] = useState<"start" | "camera" | "pages" | "crop">("start")
  const [cropId, setCropId] = useState<string | null>(null)
  // Read when an upload ends, long after the tap that started it: the crop screen may have been opened since.
  const cropIdRef = useRef(cropId)
  cropIdRef.current = cropId
  const [capture, dispatch] = useReducer(captureReducer, initialCapture)
  const schemeInput = useRef<HTMLInputElement>(null)
  // Pickers the screens open from a tap: files for the camera screen's "Choose a file or photos", photos for "Add page" without a camera.
  const filesInput = useRef<HTMLInputElement>(null)
  const photosInput = useRef<HTMLInputElement>(null)
  const recent = useRecentUploads()
  const regrade = useRegradePaper()
  const dragging = useFileDragOver(mode === "upload")

  async function sendOne(file: File, key: string, crops = [] as ReturnType<typeof pageCrops>) {
    setReceived((r) => r.map((f) => (f.key === key ? { ...f, state: "sending" } : f)))
    try {
      await uploadTeacherScan(file, { markScheme: scheme, crops })
      setReceived((r) => r.map((f) => (f.key === key ? { ...f, state: "sent" } : f)))
      void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
    } catch (err) {
      setReceived((r) => r.map((f) => (f.key === key ? { ...f, state: "failed" } : f)))
      setFailedRows((rows) => [
        ...rows,
        {
          file,
          row: {
            key: `failed-${key}`, title: file.name, sub: "1 paper · just now", paperId: null,
            status: { text: (err as { status?: number }).status === 0 ? "Couldn’t send · no connection" : teacherMutationFailureMessage(err), tone: "bad" },
            action: { kind: "retry", label: "Retry", tone: "tonal" },
          },
        },
      ])
    }
  }

  // The first page of each picked file, drawn in the browser so the row is never blank while it uploads.
  const thumbUrls = useRef<string[]>([])
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false; thumbUrls.current.forEach((u) => URL.revokeObjectURL(u)) }
  }, [])
  async function attachThumb(file: File, key: string) {
    const blob = await firstPageThumb(file)
    if (!blob || !alive.current) return
    const url = URL.createObjectURL(blob)
    thumbUrls.current.push(url)
    setReceived((r) => r.map((f) => (f.key === key ? { ...f, thumb: url } : f)))
  }

  async function onFiles(files: File[]) {
    const entries = files.map((file) => ({ file, key: randomUuid(), skipped: skipReason(file) }))
    setReceived((r) => [...r, ...entries.map(({ file, key, skipped }): ReceivedFile => ({ key, name: file.name, size: file.size, skipped, state: skipped ? "failed" : "sending" }))])
    // Previews first: they draw while the files upload one after another.
    for (const e of entries) if (!e.skipped) void attachThumb(e.file, e.key)
    for (const e of entries) if (!e.skipped) await sendOne(e.file, e.key)
  }

  // K40: files handed over from the teacher home, all of them now (multi-file).
  const handedOver = useRef(false)
  useEffect(() => {
    if (handedOver.current) return
    handedOver.current = true
    const files = (location.state as { files?: File[] } | null)?.files
    if (files?.length) {
      navigate(".", { replace: true, state: null })
      void onFiles(files)
    }
    readSharedScan().then((file) => { if (file) void onFiles([file]) }).catch(() => undefined) // K41
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // K21: a reload would lose captured pages and any upload still in flight.
  const uploading = received.some((f) => !f.skipped && f.state === "sending")
  const unsent = capture.pages.length > 0 || uploading
  useEffect(() => {
    setHasUnsubmittedScan(unsent)
    return () => setHasUnsubmittedScan(false)
  }, [unsent])

  // Free the page previews when this screen goes away.
  const pagesRef = useRef(capture.pages)
  pagesRef.current = capture.pages
  useEffect(() => () => pagesRef.current.forEach((p) => { URL.revokeObjectURL(p.url); URL.revokeObjectURL(p.originalUrl) }), [])
  // The screen going away drops a shot still encoding: it would land in a reducer nobody reads and leave its image
  // URLs alive after the revoke above has run. A camera unmounting alone (the pointer flip) never reaches this.
  const shotGen = useRef(0)
  useEffect(() => () => { shotGen.current += 1 }, [])
  // A page that leaves the stack (Remove, Delete, a retake, a re-crop, a send) frees its previews.
  useReleaseDroppedPages(capture.pages)

  function onAction(row: RecentRow) {
    switch (row.action?.kind) {
      case "open": return navigate(row.openTo ?? "/teacher/review")
      case "regrade": return row.paperId && regrade.mutate(row.paperId, { onError: (e) => toast({ title: "Couldn’t start marking again", description: teacherMutationFailureMessage(e), variant: "error" }) })
      case "add_scheme": return navigate("/teacher/schemes")
      case "retry": {
        const failed = failedRows.find((f) => f.row.key === row.key)
        if (!failed) return
        setFailedRows((rows) => rows.filter((f) => f.row.key !== row.key))
        const key = randomUuid()
        setReceived((r) => [...r, { key, name: failed.file.name, size: failed.file.size, skipped: null, state: "sending" }])
        void attachThumb(failed.file, key)
        return void sendOne(failed.file, key)
      }
      case "names": return navigate("/teacher/upload")
    }
  }

  // One send at a time: a second tap while the pages are being put into one PDF, or while the upload runs, must not
  // upload the same pages again. The ref stops taps that land before the next render; the state disables the button.
  const sendingPages = useRef(false)
  const [sendingNow, setSendingNow] = useState(false)
  async function sendCapture() {
    if (sendingPages.current) return
    sendingPages.current = true
    setSendingNow(true)
    try {
      await sendCaptureOnce()
    } finally {
      sendingPages.current = false
      setSendingNow(false)
    }
  }

  async function sendCaptureOnce() {
    const sent = capture.pages
    let file: File
    try {
      const { assemblePagesToPdf } = await import("@/lib/pdf/assemblePages")
      const blobs = await Promise.all(sent.map((p) => fetch(p.url).then((r) => r.blob())))
      file = await assemblePagesToPdf(blobs, { filename: "scan.pdf" })
    } catch {
      toast({ title: "Couldn’t put the pages into one PDF", description: "Your pages are still here. Try again, or remove the last page.", variant: "error" })
      return
    }
    const key = randomUuid()
    setReceived((r) => [...r, { key, name: file.name, size: file.size, skipped: null, state: "sending" }])
    await sendOne(file, key, pageCrops(capture))
    // Drop only the pages that were sent (their previews are freed as they leave the stack): the teacher may have taken more while the upload ran.
    const sentIds = new Set(sent.map((p) => p.id))
    for (const id of sentIds) dispatch({ type: "remove", id })
    const keptMore = pagesRef.current.some((p) => !sentIds.has(p.id))
    // The crop screen of a page that survived stays open; any other crop or pages screen goes to the pages that were kept, or to the start.
    const cropKept = cropIdRef.current !== null && !sentIds.has(cropIdRef.current)
    setPhoneStep((s) => (s === "pages" || (s === "crop" && !cropKept) ? (keptMore ? "pages" : "start") : s))
  }

  async function onPhotos(picked: File[]) {
    const { usable, skipped } = splitPicked(picked)
    const images = usable.filter((f) => f.type.startsWith("image/"))
    const left = [...skipped, ...usable.filter((f) => !images.includes(f)).map((f) => ({ name: f.name, reason: "only photos can be added here" }))]
    if (left.length > 0) toast({ title: left.length === 1 ? "A file was skipped" : `${left.length} files were skipped`, description: `${left[0].name}: ${left[0].reason}.`, variant: "error" })
    if (images.length === 0) return
    // The screen going away while a photo is read leaves its url with no owner: free it and read no more.
    const readAt = shotGen.current
    for (const file of images) {
      const page = await photoToPage(file)
      if (readAt !== shotGen.current) { URL.revokeObjectURL(page.url); URL.revokeObjectURL(page.originalUrl); return }
      dispatch({ type: "captured", page })
    }
    setPhoneStep("pages")
  }

  // The pickers are always mounted: the camera screen's "Choose a file or photos" clicks one in the same tap.
  const pickers = (
    <>
      <input ref={filesInput} type="file" accept={SCAN_ACCEPT} multiple hidden onChange={(e) => { const f = [...(e.target.files ?? [])]; e.target.value = ""; if (f.length) void onFiles(f) }} />
      <input ref={photosInput} type="file" accept={IMAGE_ACCEPT} multiple hidden onChange={(e) => { const f = [...(e.target.files ?? [])]; e.target.value = ""; if (f.length) void onPhotos(f) }} />
    </>
  )
  const step = teacherStep(phoneStep, camera, capture.pages.length)
  // The camera screen's picker button unmounts as the step changes, which drops focus to BODY. Put it on the new
  // screen (its heading, or the page for the pages grid) once the old button is gone; the picker itself is untouched.
  const heading = useRef<HTMLHeadingElement>(null)
  const refocus = useRef(false)
  useEffect(() => {
    if (!refocus.current) return
    if (step === "camera" || step === "crop") { refocus.current = false; return }
    const active = document.activeElement
    if (active && active !== document.body) return
    ;(step === "start" ? heading.current : document.getElementById(MAIN_CONTENT_ID))?.focus()
    if (step !== "start") refocus.current = false
  }, [step])
  const cropPage = capture.pages.find((p) => p.id === cropId)

  // K44: teacher phone capture. Only the camera needs a camera; pages and crop show on any device.
  let screen: ReactNode
  if (step === "camera") {
    screen = <ScannerCamera capture={capture} dispatch={dispatch} autoStart shotGen={shotGen} onDone={() => setPhoneStep("pages")} onClose={() => setPhoneStep("start")} onOpenUploadSheet={() => { refocus.current = true; filesInput.current?.click(); setPhoneStep("start") }} />
  } else if (step === "pages") {
    screen = (
      <PagesReview
        capture={capture}
        onBack={() => setPhoneStep(camera ? "camera" : "start")}
        onEdit={(id) => { setCropId(id); setPhoneStep("crop") }}
        onRemove={(id) => dispatch({ type: "remove", id })}
        onAddPage={() => (addPageTarget(camera) === "camera" ? setPhoneStep("camera") : photosInput.current?.click())}
        onNext={() => void sendCapture()}
        nextLabel="Send for marking"
        busy={sendingNow}
      />
    )
  } else if (step === "crop" && cropPage) {
    screen = (
      <FixCrop
        page={cropPage}
        pageNo={capture.pages.indexOf(cropPage) + 1}
        onBack={() => setPhoneStep("pages")}
        onSave={(crop, url) => { dispatch({ type: "crop_saved", id: cropPage.id, crop, url }); setPhoneStep("pages") }}
        onRetake={() => { dispatch({ type: "retake", id: cropPage.id }); setPhoneStep("camera") }}
        onDelete={() => { dispatch({ type: "remove", id: cropPage.id }); setPhoneStep("pages") }}
      />
    )
  } else {
    const rows = (recent.data?.uploads ?? []).map((u) => recentRowFromUpload(u))
    screen = (
      <div className={`grid content-start gap-5 px-4 py-6 tablet:px-9 tablet:py-7 ${dragging ? "opacity-55 saturate-50" : ""}`}>
        <PageHeading ref={heading} tabIndex={-1} repeatsTitle={false} className="text-display-md focus:outline-none">Mark papers</PageHeading>
        {mode === "camera" ? (
          <button type="button" className={`${btnPrimary} w-full`} onClick={() => setPhoneStep("camera")}><Camera size={20} weight="bold" aria-hidden="true" />Scan a paper</button>
        ) : null}
        <PagesReady count={capture.pages.length} onReview={() => setPhoneStep("pages")} />
        <DropZone role="teacher" onFiles={(f) => void onFiles(f)} onPickScheme={() => schemeInput.current?.click()} schemeName={scheme?.name ?? null} error={null} />
        {received.length > 0 ? <ReceivedFiles files={received} note="Marking runs on the server, so it keeps going if you close this page." /> : null}
        <RecentUploads
          rows={rows}
          extraRows={failedRows.map((f) => f.row)}
          loading={recent.isPending}
          error={recent.isError}
          onRetry={() => void recent.refetch()}
          onAction={onAction}
          pendingPaperId={regrade.isPending ? regrade.variables ?? null : null}
        />
        <DropVeil show={dragging} onDropFiles={(f) => void onFiles(f)} inShell />
        <input ref={schemeInput} id="scheme-file" type="file" accept={SCHEME_ACCEPT} hidden onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) setScheme(f) }} />
      </div>
    )
  }
  // One tree for every step, the pickers always second: a step change must never remount the input
  // a picker is open on, or the file chosen lands on a detached node and is dropped.
  return <>{screen}{pickers}</>
}
