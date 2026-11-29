import { fetchBlobUrl, request, streamActivity, uploadWithProgress, type UploadProgress } from "@/lib/api"
import type {
  DetectResult,
  MarkingProgress,
  MarkingStreamFrame,
  PageCrop,
  PaperChoice,
  RecentUploadList,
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

/** Attach the student's own mark scheme to a scan already sent: no second upload. */
export function attachMarkScheme(paperId: string, file: File): Promise<DetectResult> {
  const form = new FormData()
  form.append("mark_scheme", file)
  return request<DetectResult>(`/student/uploads/${enc(paperId)}/mark-scheme`, { method: "PUT", body: form })
}

/** An object URL for the server's PDF of the scan. The caller revokes it. */
export function fetchMarkingPdf(paperId: string): Promise<string> {
  return fetchBlobUrl(`/marking/${enc(paperId)}/pdf`)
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
}

function scanForm(scan: File, opts: ScanUploadOptions): FormData {
  const form = new FormData()
  form.append("scan", scan)
  if (opts.markScheme) form.append("mark_scheme", opts.markScheme)
  if (opts.crops && opts.crops.length > 0) form.append("crops", JSON.stringify(opts.crops))
  return form
}

export function uploadStudentScan(scan: File, opts: ScanUploadOptions): Promise<StudentUploadResponse> {
  return uploadWithProgress<StudentUploadResponse>("/student/uploads", scanForm(scan, opts), {
    onProgress: opts.onProgress,
    signal: opts.signal,
    headers: opts.idempotencyKey ? { "Idempotency-Key": opts.idempotencyKey } : undefined,
  })
}

/** Teacher upload with real byte progress (the old `uploadPaper` used `fetch`, which cannot report it). */
export function uploadTeacherScan(scan: File, opts: ScanUploadOptions): Promise<UploadResponse> {
  return uploadWithProgress<UploadResponse>("/papers/upload", scanForm(scan, opts), {
    onProgress: opts.onProgress,
    signal: opts.signal,
  })
}
