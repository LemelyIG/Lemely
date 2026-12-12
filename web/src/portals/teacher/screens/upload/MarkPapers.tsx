/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from "react"
import { useLocation, useNavigate } from "react-router-dom"
import { DropVeil, useFileDragOver } from "@/components/scan/DropVeil"
import { BatchSheet, ReleaseConfirmSheet } from "@/components/scan/BatchSheet"
import { ClassPicker } from "@/components/scan/ClassPicker"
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
import { getSession } from "@/lib/auth/storage"
import { useRegradePaper, useTeacherClasses } from "@/lib/hooks/useTeacherApi"
import { markingKeys, useBatch, useChooseStudent, useRecentUploads, useReleaseBatch, useRetryCoverRead, useShowPaper } from "@/lib/hooks/useMarkingApi"
import { createBatch, uploadTeacherScan } from "@/lib/markingApi"
import { batchesBeingSent, hasUnsentWork, isReleaseHeld, retryPlan } from "@/lib/marking/bulkUpload"
import { BATCH_COPY } from "@/lib/marking/linkCopy"
import { sendBatchFiles, type FailedRow, type SendItem, type SentFile } from "@/lib/marking/sendSession"
import { holdRelease, linkLine, movedToast, recentRowFromUpload, releaseErrorCopy, resultsPath, type LinkActionKind, type LinkProblem } from "@/lib/marking/viewModel"
import type { Batch, ClassResult, RecentUpload, StudentOption } from "@/lib/markingTypes"
import { captureReducer, initialCapture, pageCrops } from "@/lib/scan/captureModel"
import { addPagesTipDone, markAddPagesTipDone } from "@/lib/scan/addPagesTip"
import { useAutoOrder } from "@/lib/scan/pageNumbers"
import { useNormalisedPages } from "@/lib/scan/useNormalisedPages"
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
  const [received, setReceived] = useState<SentFile[]>([])
  const [failedRows, setFailedRows] = useState<FailedRow[]>([])
  const [batchSheet, setBatchSheet] = useState<string | null>(null)
  const [confirmId, setConfirmId] = useState<string | null>(null)
  const [classPick, setClassPick] = useState<ClassResult[] | null>(null)
  const [problems, setProblems] = useState<Record<string, { problem: LinkProblem; option: StudentOption | null }>>({})
  const [scheme, setScheme] = useState<File | null>(null)
  const [phoneStep, setPhoneStep] = useState<"start" | "camera" | "pages" | "crop">("start")
  const [cropId, setCropId] = useState<string | null>(null)
  // The teacher has added pages to a scan: the order step explains itself once.
  const [added, setAdded] = useState(false)
  const [tipDone, setTipDone] = useState(addPagesTipDone)
  // Read when an upload ends, long after the tap that started it: the crop screen may have been opened since.
  const cropIdRef = useRef(cropId)
  cropIdRef.current = cropId
  const [capture, dispatch] = useReducer(captureReducer, initialCapture)
  // Each page is made ready in the background as it is shot, so Send has little left to wait for.
  const assembleScan = useNormalisedPages(capture.pages)
  const schemeInput = useRef<HTMLInputElement>(null)
  // Pickers the screens open from a tap: files for the camera screen's "Choose a file or photos", photos for "Add page" without a camera.
  const filesInput = useRef<HTMLInputElement>(null)
  const photosInput = useRef<HTMLInputElement>(null)
  const recent = useRecentUploads()
  const regrade = useRegradePaper()
  const classes = useTeacherClasses()
  const chooseStudent = useChooseStudent()
  const release = useReleaseBatch()
  const retryRead = useRetryCoverRead()
  const showPaper = useShowPaper()
  const showBatch = useReleaseBatch()
  const confirmBatch = useBatch(confirmId)
  const dragging = useFileDragOver(mode === "upload")

  /**
   * Send files as one upload: one batch is opened (or `joinBatch` is joined, for a retry), then each file goes
   * up into it, a few at a time, each with its own progress.
   */
  async function sendFiles(items: SendItem[], joinBatch: string | null = null) {
    // Read before anything leaves: a sign-out mid-upload must not hand the file to the next account. A retry keeps the original.
    const ownerId = getSession()?.userId
    await sendBatchFiles({
      items: items.map((i) => ({ ...i, ownerId: i.ownerId ?? ownerId })),
      joinBatch,
      markScheme: scheme,
      group: randomUuid(),
      api: { createBatch, upload: uploadTeacherScan },
      state: { setReceived, setFailedRows },
      refreshRecent: () => void queryClient.invalidateQueries({ queryKey: markingKeys.recent }),
    })
  }

  /**
   * A file that failed goes up again with the files that failed beside it, into the batch it was part of. A batch
   * that could not be opened, or was released meanwhile, is replaced by one new batch for all of them.
   */
  function retryFile(key: string) {
    const plan = retryPlan(failedRows, key)
    if (!plan) return
    const going = new Set(plan.keys)
    const items = failedRows.filter((f) => going.has(f.key)).map((f): SendItem => ({ key: f.key, file: f.file, crops: f.crops, ownerId: f.ownerId }))
    setFailedRows((rows) => rows.filter((f) => !going.has(f.key)))
    void sendFiles(items, plan.batchId)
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
    const toSend = entries.filter((e) => !e.skipped).map(({ file, key }) => ({ file, key }))
    if (toSend.length > 0) await sendFiles(toSend)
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

  // K21: a reload would lose captured pages, any upload still in flight and any failed file held for a retry.
  const unsent = hasUnsentWork({ pages: capture.pages.length, received, failedRows })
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

  const uploads = recent.data?.uploads ?? []
  // Files still going up cannot be released into: the batch would refuse them. Release waits for them.
  const sending = useMemo(() => batchesBeingSent(received), [received])
  const uploadFor = (paperId: string): RecentUpload | undefined => uploads.find((u) => u.paperId === paperId)
  // What the batch sheet draws for a paper uploaded in this tab: its first page, and the file's name.
  const { thumbs, titles } = useMemo(() => {
    const thumb: Record<string, string> = {}
    const title: Record<string, string> = {}
    for (const f of received) {
      if (!f.paperId) continue
      title[f.paperId] = f.name
      if (f.thumb) thumb[f.paperId] = f.thumb
    }
    return { thumbs: thumb, titles: title }
  }, [received])

  /** Save a student choice. A failure leaves the old name showing and says why on that paper's line; a move after release says who lost it. */
  async function choose(paperId: string, option: StudentOption | null, batchId: string | null) {
    const batch = batchId ? queryClient.getQueryData<Batch>(markingKeys.batch(batchId)) : undefined
    const before = batch?.papers.find((p) => p.paperId === paperId)?.link ?? uploadFor(paperId)?.link ?? null
    const released = batch?.released ?? uploadFor(paperId)?.released === true
    const result = await chooseStudent(paperId, option, batchId)
    if (!result.ok) {
      setProblems((p) => ({ ...p, [paperId]: { problem: result.problem, option } }))
      return
    }
    setProblems((p) => {
      if (!(paperId in p)) return p
      const rest = { ...p }
      delete rest[paperId]
      return rest
    })
    const from = before?.student
    if (released && option && from && from.studentId !== option.studentId) toast({ title: movedToast(option.displayName, from.displayName) })
  }

  function linkAction(paperId: string, batchId: string | null, kind: LinkActionKind) {
    switch (kind) {
      case "leave_unlinked": return void choose(paperId, null, batchId)
      case "go_to_classes": return navigate("/teacher/classes")
      case "retry_read": return retryRead.mutate(paperId, { onError: (e) => toast({ title: "Couldn’t check the name", description: teacherMutationFailureMessage(e), variant: "error" }) })
      case "retry_save": {
        const failed = problems[paperId]
        return failed ? void choose(paperId, failed.option, batchId) : undefined
      }
      // "change" and "choose" open the student picker, which saves through `chooser`.
    }
  }

  const chooser = (paperId: string, batchId: string | null) => ({
    paperId,
    onChoose: (option: StudentOption | null) => void choose(paperId, option, batchId),
  })

  function tryShowAgain(paperId: string) {
    showPaper.mutate(paperId, { onError: (e) => toast({ title: "Couldn’t show that paper", description: teacherMutationFailureMessage(e), variant: "error" }) })
  }

  /** Release is repeatable and writes again every student copy that is missing, so it is the retry for a batch of several papers. */
  function tryShowBatchAgain(batchId: string) {
    showBatch.mutate(batchId, { onError: (e) => toast({ title: "Couldn’t show those papers", description: teacherMutationFailureMessage(e), variant: "error" }) })
  }

  function onAction(row: RecentRow) {
    switch (row.action?.kind) {
      case "open":
        if (row.openTo === "pick-class") return setClassPick(row.classResults ?? [])
        return row.openTo ? navigate(row.openTo) : undefined
      case "regrade": return row.paperId && regrade.mutate(row.paperId, { onError: (e) => toast({ title: "Couldn’t start marking again", description: teacherMutationFailureMessage(e), variant: "error" }) })
      case "add_scheme": return navigate("/teacher/schemes")
      case "retry": return retryFile(failedRows.find((f) => f.row.key === row.key)?.key ?? "")
      case "names": return openBatch(row)
      case "release": return row.batchId ? setConfirmId(row.batchId) : undefined
      case "show": return row.paperId ? tryShowAgain(row.paperId) : undefined
      case "show_batch": return row.batchId ? tryShowBatchAgain(row.batchId) : undefined
    }
  }

  /** The batch's papers and names, for a batch of the teacher's own. A colleague's batch has no sheet. */
  function openBatch(row: RecentRow) {
    const own = row.paperId ? uploadFor(row.paperId)?.released != null : false
    if (row.batchId && own) setBatchSheet(row.batchId)
    else navigate("/teacher/upload")
  }

  // One send at a time: the pages are the ones on screen when it starts, and the review stays locked until it ends.
  const [sendingPages, setSendingPages] = useState(false)
  const sendingPagesRef = useRef(false)

  async function sendCapture() {
    if (sendingPagesRef.current) return
    sendingPagesRef.current = true
    setSendingPages(true)
    try {
      const sent = capture.pages
      let file: File
      try {
        file = await assembleScan("scan.pdf")
      } catch {
        toast({ title: "Couldn’t put the pages into one PDF", description: "Your pages are still here. Try again, or remove the last page.", variant: "error" })
        return
      }
      const key = randomUuid()
      setReceived((r) => [...r, { key, name: file.name, size: file.size, skipped: null, state: "sending" }])
      await sendFiles([{ key, file, crops: pageCrops(capture) }])
      // Drop only the pages that were sent (their previews are freed as they leave the stack): the teacher may have taken more while the upload ran.
      const sentIds = new Set(sent.map((p) => p.id))
      for (const id of sentIds) dispatch({ type: "remove", id })
      const keptMore = pagesRef.current.some((p) => !sentIds.has(p.id))
      // The crop screen of a page that survived stays open; any other crop or pages screen goes to the pages that were kept, or to the start.
      const cropKept = cropIdRef.current !== null && !sentIds.has(cropIdRef.current)
      setPhoneStep((s) => (s === "pages" || (s === "crop" && !cropKept) ? (keptMore ? "pages" : "start") : s))
    } finally {
      sendingPagesRef.current = false
      setSendingPages(false)
    }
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
  // Pages added to a scan are put in order by the number printed on them, once a reader for those numbers is installed.
  useAutoOrder(capture, dispatch, step === "pages")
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
        pending={sendingPages}
        onBack={() => setPhoneStep(camera ? "camera" : "start")}
        onEdit={(id) => { setCropId(id); setPhoneStep("crop") }}
        onRemove={(id) => dispatch({ type: "remove", id })}
        onAddPage={() => {
          setAdded(true)
          if (addPageTarget(camera) === "camera") setPhoneStep("camera")
          else photosInput.current?.click()
        }}
        onMove={(id, to) => dispatch({ type: "move", id, to })}
        onSort={() => dispatch({ type: "sort" })}
        onUnsort={() => dispatch({ type: "unsort" })}
        onPlace={(id, page) => dispatch({ type: "place", id, page })}
        tip={added && !tipDone ? { role: "teacher", onDone: () => { markAddPagesTipDone(); setTipDone(true) } } : null}
        onNext={() => void sendCapture()}
        nextLabel="Send for marking"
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
    const rows = uploads.map((u) => {
      const row = holdRelease(recentRowFromUpload(u), sending)
      const problem = problems[u.paperId]?.problem
      return problem && row.link ? { ...row, link: linkLine(u.link, problem) } : row
    })
    const problemOf = Object.fromEntries(Object.entries(problems).map(([id, p]) => [id, p.problem]))
    const confirmUpload = confirmId ? uploads.find((u) => u.batchId === confirmId) : undefined
    screen = (
      <div className={`grid content-start gap-5 px-4 py-6 tablet:px-9 tablet:py-7 ${dragging ? "opacity-55 saturate-50" : ""}`}>
        <PageHeading ref={heading} tabIndex={-1} repeatsTitle={false} className="text-display-md focus:outline-none">Mark papers</PageHeading>
        {mode === "camera" ? (
          <button type="button" className={`${btnPrimary} w-full`} onClick={() => setPhoneStep("camera")}><Camera size={20} weight="bold" aria-hidden="true" />Scan a paper</button>
        ) : null}
        <PagesReady count={capture.pages.length} onReview={() => setPhoneStep("pages")} />
        <DropZone role="teacher" onFiles={(f) => void onFiles(f)} onPickScheme={() => schemeInput.current?.click()} schemeName={scheme?.name ?? null} error={null} noClasses={classes.isSuccess && classes.data.classes.length === 0} onGoToClasses={() => navigate("/teacher/classes")} />
        {received.length > 0 ? <ReceivedFiles files={received} note="Marking runs on the server, so it keeps going if you close this page." onRetry={retryFile} /> : null}
        <RecentUploads
          rows={rows}
          extraRows={failedRows.map((f) => f.row)}
          loading={recent.isPending}
          error={recent.isError}
          onRetry={() => void recent.refetch()}
          onAction={onAction}
          onLinkAction={(row, kind) => row.paperId && linkAction(row.paperId, row.batchId ?? null, kind)}
          onOpenBatch={openBatch}
          onChip={(to) => navigate(to)}
          chooserFor={(row) => {
            const link = row.paperId ? uploadFor(row.paperId)?.link : null
            return row.paperId ? { ...chooser(row.paperId, row.batchId ?? null), selectedId: link?.student?.studentId ?? null } : undefined
          }}
          pendingPaperId={regrade.isPending ? regrade.variables ?? null : null}
        />
        <BatchSheet
          batchId={batchSheet}
          open={batchSheet !== null}
          onOpenChange={(open) => !open && setBatchSheet(null)}
          thumbs={thumbs}
          titles={titles}
          problems={problemOf}
          chooserFor={(paperId) => chooser(paperId, batchSheet)}
          onLinkAction={(paperId, kind) => linkAction(paperId, batchSheet, kind)}
          onTryAgain={tryShowAgain}
          onRelease={() => setConfirmId(batchSheet)}
          releaseHeld={isReleaseHeld(batchSheet, sending)}
        />
        <ReleaseConfirmSheet
          open={confirmId !== null}
          onOpenChange={(open) => {
            if (open) return
            setConfirmId(null)
            release.reset()
          }}
          ready={confirmBatch.data?.readyToRelease ?? confirmUpload?.readyToRelease ?? 0}
          missing={confirmBatch.data?.namesNeedYou ?? confirmUpload?.namesNeedYou ?? 0}
          pending={release.isPending}
          blocked={confirmBatch.isPending || isReleaseHeld(confirmId, sending)}
          error={release.isError ? releaseErrorCopy(release.error) : null}
          onConfirm={() => confirmId && release.mutate(confirmId, { onSuccess: () => { setConfirmId(null); toast({ title: BATCH_COPY.releasedNote, variant: "success" }) } })}
        />
        <ClassPicker
          open={classPick !== null}
          onOpenChange={(open) => !open && setClassPick(null)}
          classes={classPick ?? []}
          onPick={(c) => {
            setClassPick(null)
            navigate(resultsPath({ kind: "class_exam", classId: c.classId, examKey: c.examKey, studentId: null, attemptId: null }))
          }}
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
