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
  /** Set when the paper is outside the subject's window (too old, or no public scheme yet): the sentence to show. */
  refusal?: string | null
}

export type ProgressStage = "queued" | "scheme" | "extract" | "mark" | "done" | "no_scheme" | "refused"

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
  /** The uploader's own batch paper only. */
  link?: PaperLink | null
  /** A student's finished run: the attempt its result opens by (the upload id is not a result address). */
  attemptId?: string | null
}

export type MarkingStreamFrame = { type: "progress"; progress: MarkingProgress } | { type: "reconnect" }

export interface PaperChoice {
  subjectCode: string
  paperNumber: number
  variant: number
  /** "January" is Pearson Edexcel's only; Cambridge papers never carry it. */
  sessionMonth: "May/June" | "Oct/Nov" | "Feb/Mar" | "Specimen" | "January"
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

/** Which student a batch paper is linked to, or what the teacher has to do about it. */
export type LinkState =
  | "reading"
  | "auto"
  | "confirmed"
  | "declined"
  | "weak"
  | "no_match"
  | "no_name"
  | "no_roster"
  | "read_failed"

export interface LinkedStudent {
  studentId: string
  displayName: string
}

/** `student` is set only while that student is still in one of the uploader's classes. */
export interface PaperLink {
  state: LinkState
  student?: LinkedStudent | null
}

/** One student the teacher can link a paper to. `suggested` marks the matcher's best guesses. */
export interface StudentOption {
  studentId: string
  displayName: string
  className: string
  suggested: boolean
}

export interface StudentOptions {
  link: PaperLink
  options: StudentOption[]
}

export interface BatchCreated {
  batchId: string
}

export type PaperStatus = "pending" | "processing" | "complete" | "failed"

export interface BatchPaper {
  paperId: string
  status: PaperStatus
  link: PaperLink | null
  /** The student can see this paper's marking. */
  released: boolean
  /** It should be visible, but the student's copy was never written. */
  notShown: boolean
}

/** Where a released batch's papers landed: one entry per class and exam. */
export interface ClassResult {
  classId: string
  className: string
  examKey: string
  papers: number
}

export interface Batch {
  batchId: string
  released: boolean
  releasedAt: string | null
  papers: BatchPaper[]
  namesNeedYou: number
  readyToRelease: number
  classResults: ClassResult[]
}

export interface RecentUpload {
  paperId: string
  title: string
  code: string | null
  uploadedAt: string
  papers: number
  kind: "queued" | "marking" | "marked" | "stopped" | "no_scheme" | "refused"
  done: number | null
  total: number | null
  toReview: number | null
  /** Papers in the batch that need the teacher to name a student. Set for the uploader's own batch. */
  namesNeedYou: number | null
  /** Set by the server only on a colleague's paper, for a school admin. */
  uploaderName?: string | null
  /** Null until the upload resolves to a class exam or a student's paper. */
  results?: UploadResults | null
  /** Null only for a paper uploaded before batches. */
  batchId?: string | null
  /** A single-paper batch's link, for the uploader only. */
  link?: PaperLink | null
  /** The uploader's own batch only; absent on a colleague's. */
  released?: boolean | null
  /** A released, linked, finished paper the student cannot see yet. */
  notShown?: boolean
  /** The uploader's released batch only. */
  classResults?: ClassResult[]
  /** Finished, linked papers ready to release. The uploader's own batch only; absent on a colleague's. */
  readyToRelease?: number | null
}

export interface RecentUploadList {
  uploads: RecentUpload[]
}
