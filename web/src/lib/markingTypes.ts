/* Wire types for marking progress, the paper check and recent uploads (redesign L6).
 * Mirrors lemely/web/schemas_marking.py field for field. */

/** One question on the board. `blank` is filled by L12; L6 never sets it. */
export interface TileQuestion {
  id: string
  state: "waiting" | "done" | "missing" | "stopped"
  blank?: boolean | null
}

export interface PaperFound {
  subjectCode: string
  subjectName: string | null
  paperNumber: number
  variant: number
  sessionMonth: string
  sessionYear: number | null
  /** "0580/42" */
  code: string
  /** How many pages this paper has, when known. The scan's own count is compared against it. */
  expectedPages?: number | null
}

export type SchemeSource = "own" | "official" | "none" | "unknown"

export interface DetectResult {
  paper: PaperFound | null
  schemeSource: SchemeSource
}

export type ProgressStage = "queued" | "scheme" | "extract" | "mark" | "done" | "no_scheme"

export interface MarkingProgress {
  paperId: string
  status: "pending" | "processing" | "complete" | "failed"
  stage: ProgressStage | null
  lost: boolean
  questions: TileQuestion[]
  done: number
  total: number | null
  etaSeconds: number | null
  paper: PaperFound | null
  error: string | null
  missingPages: number[]
}

export type MarkingStreamFrame = { type: "progress"; progress: MarkingProgress } | { type: "reconnect" }

export interface PaperChoice {
  subjectCode: string
  paperNumber: number
  variant: number
  sessionMonth: "May/June" | "Oct/Nov" | "Feb/Mar" | "Specimen"
  sessionYear: number | null
}

/** Four corners as fractions of the photo (TL, TR, BR, BL) plus rotation. */
export interface PageCrop {
  page: number
  corners: [number, number][]
  rotation: 0 | 90 | 180 | 270
}

/** Where a marked upload's results live (L8's pages), set by the server for the uploader's own paper. */
export interface UploadResults {
  kind: "class_exam" | "student_paper"
  classId: string | null
  examKey: string | null
  studentId: string | null
  attemptId: string | null
}

export interface RecentUpload {
  paperId: string
  title: string
  code: string | null
  uploadedAt: string
  papers: number
  kind: "queued" | "marking" | "marked" | "stopped" | "no_scheme"
  done: number | null
  total: number | null
  toReview: number | null
  /** L12 fills this for class sets. */
  namesNeedYou: number | null
  /** Set by the server only on a colleague's paper, for a school admin. */
  uploaderName?: string | null
  /** Null until the upload resolves to a class exam or a student's paper. */
  results?: UploadResults | null
}

export interface RecentUploadList {
  uploads: RecentUpload[]
}
