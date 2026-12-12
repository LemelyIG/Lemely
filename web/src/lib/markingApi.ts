import { fetchBlobDownload, request, streamActivity, uploadWithProgress, type BlobDownload, type UploadProgress } from "@/lib/api"
import type {
  Batch,
  BatchCreated,
  BatchPaper,
  DetectResult,
  MarkingProgress,
  MarkingStreamFrame,
  PageCrop,
  PaperChoice,
  PaperLink,
  RecentUploadList,
  StudentOptions,
} from "@/lib/markingTypes"
import type { StudentUploadResponse } from "@/lib/studentTypes"
import type { UploadResponse } from "@/lib/teacherTypes"

const enc = encodeURIComponent

export function getMarkingProgress(paperId: string): Promise<MarkingProgress> {
  return request<MarkingProgress>(`/marking/${enc(paperId)}/progress`)
}

/** The DB-backed progress stream. Comment heartbeats are skipped by `streamActivity`. */
export function streamMarkingProgress(paperId: string, signal?: AbortSignal): AsyncGenerator<MarkingStreamFrame> {
  return streamActivity(`/marking/${enc(paperId)}/events`, { method: "GET", signal }) as AsyncGenerator<MarkingStreamFrame>
}

export function detectPaper(paperId: string): Promise<DetectResult> {
  return request<DetectResult>(`/student/uploads/${enc(paperId)}/detect`, { method: "POST" })
}

export function choosePaper(paperId: string, choice: PaperChoice): Promise<DetectResult> {
  return request<DetectResult>(`/student/uploads/${enc(paperId)}/paper`, {
    method: "PUT",
    body: JSON.stringify(choice),
    headers: { "Content-Type": "application/json" },
  })
}

/**
 * Remove a scan the student replaced by sending the pages again. The server removes only a scan no marking run
 * has claimed: a marked paper or one being marked is a 409, and this is never how a marked paper is deleted.
 */
export function discardUpload(paperId: string): Promise<void> {
  return request<void>(`/student/uploads/${enc(paperId)}`, { method: "DELETE" })
}

/** Attach the student's own mark scheme to a scan already sent: no second upload. */
export function attachMarkScheme(paperId: string, file: File): Promise<DetectResult> {
  const form = new FormData()
  form.append("mark_scheme", file)
  return request<DetectResult>(`/student/uploads/${enc(paperId)}/mark-scheme`, { method: "PUT", body: form })
}

/** An object URL for the server's PDF of the scan, with the name the server gave it. The caller revokes the URL. */
export function fetchMarkingPdf(paperId: string): Promise<BlobDownload> {
  return fetchBlobDownload(`/marking/${enc(paperId)}/pdf`)
}

export function getRecentUploads(limit = 10): Promise<RecentUploadList> {
  return request<RecentUploadList>(`/teacher/uploads/recent?limit=${limit}`)
}

export interface ScanUploadOptions {
  markScheme?: File | null
  crops?: PageCrop[]
  onProgress?: (progress: UploadProgress) => void
  signal?: AbortSignal
  idempotencyKey?: string
  /** The account that started this upload. A retry after another account signs in fails instead of sending the scan under it. */
  ownerId?: string
  /** The upload batch this scan joins. Left out, the server makes a batch of one. */
  batchId?: string
}

function scanForm(scan: File, opts: ScanUploadOptions): FormData {
  const form = new FormData()
  form.append("scan", scan)
  if (opts.markScheme) form.append("mark_scheme", opts.markScheme)
  if (opts.crops && opts.crops.length > 0) form.append("crops", JSON.stringify(opts.crops))
  if (opts.batchId) form.append("batch_id", opts.batchId)
  return form
}

function uploadOptions(opts: ScanUploadOptions) {
  return {
    onProgress: opts.onProgress,
    signal: opts.signal,
    ownerId: opts.ownerId,
    headers: opts.idempotencyKey ? { "Idempotency-Key": opts.idempotencyKey } : undefined,
  }
}

export function uploadStudentScan(scan: File, opts: ScanUploadOptions): Promise<StudentUploadResponse> {
  return uploadWithProgress<StudentUploadResponse>("/student/uploads", scanForm(scan, opts), uploadOptions(opts))
}

/**
 * Teacher upload with real byte progress (the old `uploadPaper` used `fetch`, which cannot report it). With an
 * `idempotencyKey`, a retry of the same upload (a lost response, a second tap) answers with the first paper.
 */
export function uploadTeacherScan(scan: File, opts: ScanUploadOptions): Promise<UploadResponse> {
  return uploadWithProgress<UploadResponse>("/papers/upload", scanForm(scan, opts), uploadOptions(opts))
}

/** Open an upload batch, with an optional mark scheme its papers share. */
export function createBatch(markScheme?: File | null): Promise<BatchCreated> {
  if (!markScheme) return request<BatchCreated>("/papers/batches", { method: "POST" })
  const form = new FormData()
  form.append("mark_scheme", markScheme)
  return request<BatchCreated>("/papers/batches", { method: "POST", body: form })
}

export function getBatch(batchId: string): Promise<Batch> {
  return request<Batch>(`/papers/batches/${enc(batchId)}`)
}

/** Release the batch's marking to its linked students. Repeatable. */
export function releaseBatch(batchId: string): Promise<Batch> {
  return request<Batch>(`/papers/batches/${enc(batchId)}/release`, { method: "POST" })
}

/** The uploader's roster to choose from, with the matcher's guesses first. */
export function getStudentOptions(paperId: string): Promise<StudentOptions> {
  return request<StudentOptions>(`/papers/${enc(paperId)}/student-options`)
}

/** Confirm a student for a paper, or `null` to leave it unlinked. */
export function setPaperStudent(paperId: string, studentId: string | null): Promise<StudentOptions> {
  return request<StudentOptions>(`/papers/${enc(paperId)}/student`, {
    method: "PUT",
    body: JSON.stringify({ studentId }),
    headers: { "Content-Type": "application/json" },
  })
}

/** Read the cover again after a failed read. Answers 202 with the link, now reading. */
export function retryCoverRead(paperId: string): Promise<PaperLink> {
  return request<PaperLink>(`/papers/${enc(paperId)}/cover/retry`, { method: "POST" })
}

/** Write a released paper's student copy again. Idempotent. */
export function showPaperToStudent(paperId: string): Promise<BatchPaper> {
  return request<BatchPaper>(`/papers/${enc(paperId)}/show`, { method: "POST" })
}
