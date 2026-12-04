/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useMemo, useReducer, useRef, useState } from "react"
import { useLocation, useNavigate } from "react-router-dom"
import { DropVeil, useFileDragOver } from "@/components/scan/DropVeil"
import { BatchSheet, ReleaseConfirmSheet } from "@/components/scan/BatchSheet"
import { ClassPicker } from "@/components/scan/ClassPicker"
import { DropZone } from "@/components/scan/DropZone"
import { FixCrop } from "@/components/scan/FixCrop"
import { PagesReview } from "@/components/scan/PagesReview"
import { ReceivedFiles, type ReceivedFile } from "@/components/scan/ReceivedFiles"
import { RecentUploads, type RecentRow } from "@/components/scan/RecentUploads"
import { ScannerCamera } from "@/components/scan/ScannerCamera"
import { PageHeading } from "@/components/ui/page-heading"
import { useToast } from "@/components/ui/toast"
import { setHasUnsubmittedScan } from "@/lib/activeScanGuard"
import { useRegradePaper, useTeacherClasses } from "@/lib/hooks/useTeacherApi"
import { markingKeys, useBatch, useChooseStudent, useRecentUploads, useReleaseBatch, useRetryCoverRead, useShowPaper } from "@/lib/hooks/useMarkingApi"
import { createBatch, uploadTeacherScan } from "@/lib/markingApi"
import { batchesBeingSent, isBatchClosed, retryPlan, runBulkUpload, type FailedUpload } from "@/lib/marking/bulkUpload"
import { BATCH_COPY } from "@/lib/marking/linkCopy"
import { holdRelease, linkLine, movedToast, recentRowFromUpload, resultsPath, type LinkActionKind, type LinkProblem } from "@/lib/marking/viewModel"
import type { Batch, ClassResult, RecentUpload, StudentOption } from "@/lib/markingTypes"
import type { UploadResponse } from "@/lib/teacherTypes"
import { captureReducer, initialCapture, pageCrops } from "@/lib/scan/captureModel"
import { skipReason } from "@/lib/scan/acceptFiles"
import { firstPageThumb } from "@/lib/scan/pdfThumbs"
import { entryMode } from "@/lib/scan/entryMode"
import { readSharedScan } from "@/lib/sharedScan"
import { SCHEME_ACCEPT } from "@/lib/scanAccept"
import { teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import { randomUuid } from "@/lib/uuid"
import { useQueryClient } from "@tanstack/react-query"

type SentFile = ReceivedFile & { paperId?: string; /** The batch it is going up into, once that is open. */ batchId?: string }
interface SendItem { key: string; file: File; crops?: ReturnType<typeof pageCrops> }
interface FailedRow extends FailedUpload { row: RecentRow; file: File; crops?: ReturnType<typeof pageCrops> }

export function MarkPapers() {
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const { toast } = useToast()
  const mode = entryMode(window.matchMedia?.bind(window))
  const [received, setReceived] = useState<SentFile[]>([])
  const [failedRows, setFailedRows] = useState<FailedRow[]>([])
  const [batchSheet, setBatchSheet] = useState<string | null>(null)
  const [confirmId, setConfirmId] = useState<string | null>(null)
  const [classPick, setClassPick] = useState<ClassResult[] | null>(null)
  const [problems, setProblems] = useState<Record<string, { problem: LinkProblem; option: StudentOption | null }>>({})
  const [scheme, setScheme] = useState<File | null>(null)
  const [phoneStep, setPhoneStep] = useState<"start" | "camera" | "pages" | "crop">("start")
  const [cropId, setCropId] = useState<string | null>(null)
  const [capture, dispatch] = useReducer(captureReducer, initialCapture)
  const schemeInput = useRef<HTMLInputElement>(null)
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
    const keys = new Set(items.map((i) => i.key))
    const byFile = new Map(items.map((i) => [i.file, i]))
    const group = randomUuid()
    setReceived((r) => r.map((f) => (keys.has(f.key) ? { ...f, state: "sending", progress: undefined, batchId: joinBatch ?? undefined } : f)))
    let batchId = joinBatch
    await runBulkUpload({
      files: items.map(({ key, file }) => ({ key, file })),
      batchId: joinBatch ?? undefined,
      markScheme: scheme,
      api: {
        createBatch: async (markScheme) => {
          const created = await createBatch(markScheme)
          batchId = created.batchId
          setReceived((r) => r.map((f) => (keys.has(f.key) ? { ...f, batchId: created.batchId } : f)))
          return created
        },
        upload: (file, opts) => uploadTeacherScan(file, { batchId: opts.batchId, crops: byFile.get(file)?.crops, onProgress: opts.onProgress }),
      },
      onProgress: (key, p) =>
        setReceived((r) => r.map((f) => (f.key === key ? { ...f, progress: p.total ? Math.min(1, p.loaded / p.total) : undefined } : f))),
      onDone: (key, result) => {
        const paperId = (result as UploadResponse).paperId
        setReceived((r) => r.map((f) => (f.key === key ? { ...f, state: "sent", progress: undefined, paperId } : f)))
        void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
      },
      onFail: (key, err) => {
        const item = items.find((i) => i.key === key)
        setReceived((r) => r.map((f) => (f.key === key ? { ...f, state: "failed", progress: undefined } : f)))
        if (!item) return
        setFailedRows((rows) => [
          ...rows.filter((f) => f.key !== key),
          {
            key,
            file: item.file,
            crops: item.crops,
            group,
            batchId,
            closed: isBatchClosed(err),
            row: {
              key: `failed-${key}`, title: item.file.name, sub: "1 paper · just now", paperId: null,
              status: { text: (err as { status?: number }).status === 0 ? "Couldn’t send · no connection" : teacherMutationFailureMessage(err), tone: "bad" },
              action: { kind: "retry", label: "Retry", tone: "tonal" },
            },
          },
        ])
      },
    })
    void queryClient.invalidateQueries({ queryKey: markingKeys.recent })
  }

  /**
   * A file that failed goes up again with the files that failed beside it, into the batch it was part of. A batch
   * that could not be opened, or was released meanwhile, is replaced by one new batch for all of them.
   */
  function retryFile(key: string) {
    const plan = retryPlan(failedRows, key)
    if (!plan) return
    const going = new Set(plan.keys)
    const items = failedRows.filter((f) => going.has(f.key)).map((f): SendItem => ({ key: f.key, file: f.file, crops: f.crops }))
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
        return navigate(row.openTo ?? "/teacher/review")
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

  async function sendCapture() {
    let file: File
    try {
      const { assemblePagesToPdf } = await import("@/lib/pdf/assemblePages")
      const blobs = await Promise.all(capture.pages.map((p) => fetch(p.url).then((r) => r.blob())))
      file = await assemblePagesToPdf(blobs, { filename: "scan.pdf" })
    } catch {
      toast({ title: "Couldn’t put the pages into one PDF", description: "Your pages are still here. Try again, or retake the last page.", variant: "error" })
      return
    }
    const key = randomUuid()
    setReceived((r) => [...r, { key, name: file.name, size: file.size, skipped: null, state: "sending" }])
    await sendFiles([{ key, file, crops: pageCrops(capture) }])
    capture.pages.forEach((p) => { URL.revokeObjectURL(p.url); URL.revokeObjectURL(p.originalUrl) })
    dispatch({ type: "reset" })
    setPhoneStep("start")
  }

  // K44: teacher phone capture; desktop never gets a camera.
  if (mode === "camera" && phoneStep === "camera") {
    return <ScannerCamera capture={capture} dispatch={dispatch} autoStart onDone={() => setPhoneStep("pages")} onClose={() => setPhoneStep("start")} onOpenUploadSheet={() => setPhoneStep("start")} />
  }
  if (mode === "camera" && phoneStep === "pages") {
    return <PagesReview capture={capture} onBack={() => setPhoneStep("camera")} onEdit={(id) => { setCropId(id); setPhoneStep("crop") }} onAddPage={() => setPhoneStep("camera")} onNext={() => void sendCapture()} nextLabel="Send for marking" />
  }
  const cropPage = capture.pages.find((p) => p.id === cropId)
  if (mode === "camera" && phoneStep === "crop" && cropPage) {
    return (
      <FixCrop
        page={cropPage}
        pageNo={capture.pages.indexOf(cropPage) + 1}
        onBack={() => setPhoneStep("pages")}
        onSave={(crop, url) => { dispatch({ type: "crop_saved", id: cropPage.id, crop, url }); setPhoneStep("pages") }}
        onRetake={() => { dispatch({ type: "retake", id: cropPage.id }); setPhoneStep("camera") }}
        onDelete={() => { dispatch({ type: "remove", id: cropPage.id }); setPhoneStep("pages") }}
      />
    )
  }

  const rows = uploads.map((u) => {
    const row = holdRelease(recentRowFromUpload(u), sending)
    const problem = problems[u.paperId]?.problem
    return problem && row.link ? { ...row, link: linkLine(u.link, problem) } : row
  })
  const problemOf = Object.fromEntries(Object.entries(problems).map(([id, p]) => [id, p.problem]))
  const confirmUpload = confirmId ? uploads.find((u) => u.batchId === confirmId) : undefined
  return (
    <div className={`grid content-start gap-5 px-4 py-6 tablet:px-9 tablet:py-7 ${dragging ? "opacity-55 saturate-50" : ""}`}>
      <PageHeading repeatsTitle={false} className="text-display-md">Mark papers</PageHeading>
      {mode === "camera" ? (
        <button type="button" className="min-h-11 rounded-sheet bg-inverse-surface p-8 text-center text-lg font-bold text-inverse-on-surface" onClick={() => setPhoneStep("camera")}>Scan a paper</button>
      ) : null}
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
        releaseHeld={batchSheet !== null && sending.has(batchSheet)}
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
        blocked={confirmBatch.isPending || (confirmId !== null && sending.has(confirmId))}
        error={release.isError}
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
