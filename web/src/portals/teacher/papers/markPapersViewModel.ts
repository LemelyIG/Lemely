import type { BatchTab, PaperLifecycle, PaperLink, PaperSummary } from "@/lib/teacherTypes"
import { LINK_COPY, LEDGER_COPY } from "@/lib/marking/linkCopy"

/*
 * The grading ledger's pure view-model. One list in lifecycle order, papers that need the teacher first:
 * processing → needs review → waiting to be released → released. A paper whose review is finished is
 * waiting, not "needs review"; its next step is Release.
 */

export type Lifecycle = PaperLifecycle
export type LedgerTab = BatchTab["id"]
export type LedgerLink = PaperLink
export type LedgerPaper = PaperSummary

const RANK: Record<Lifecycle, number> = { processing: 0, failed: 1, review: 2, waiting: 3, released: 4 }

/** Lifecycle order; within a step the original order (newest first from the server) is kept. */
export function sortLedger<T extends LedgerPaper>(papers: readonly T[]): T[] {
  return papers
    .map((p, i) => ({ p, i }))
    .sort((a, b) => RANK[a.p.lifecycle] - RANK[b.p.lifecycle] || a.i - b.i)
    .map((x) => x.p)
}

/** A failed run sits with "Marking": it is the work the system still owes, not a state of its own in the funnel. */
export function tabOf(p: LedgerPaper): Exclude<LedgerTab, "all"> {
  return p.lifecycle === "failed" ? "processing" : p.lifecycle
}

export function filterLedger<T extends LedgerPaper>(papers: readonly T[], tab: LedgerTab): T[] {
  return tab === "all" ? [...papers] : papers.filter((p) => tabOf(p) === tab)
}

export type Funnel = Record<Exclude<LedgerTab, "all">, number>

export function funnelCounts(papers: readonly LedgerPaper[]): Funnel {
  const out: Funnel = { processing: 0, review: 0, waiting: 0, released: 0 }
  for (const p of papers) out[tabOf(p)] += 1
  return out
}

export interface WaitingBatch {
  batchId: string
  count: number
}

/** The batches that have papers waiting: Release works on a batch, so "Release N" is the sum over these. */
export function waitingBatches(papers: readonly LedgerPaper[]): WaitingBatch[] {
  const by = new Map<string, number>()
  for (const p of papers) {
    if (p.lifecycle === "waiting" && p.batchId) by.set(p.batchId, (by.get(p.batchId) ?? 0) + 1)
  }
  return [...by].map(([batchId, count]) => ({ batchId, count }))
}

export type ChipTone = "neutral" | "review" | "waiting" | "released" | "failed"

export function chipOf(p: LedgerPaper): { label: string; tone: ChipTone } {
  switch (p.lifecycle) {
    case "processing": return { label: LEDGER_COPY.chip.processing, tone: "neutral" }
    case "failed": return { label: LEDGER_COPY.chip.failed, tone: "failed" }
    case "review": return { label: LEDGER_COPY.chip.review, tone: "review" }
    case "waiting": return p.batchId
      ? { label: LEDGER_COPY.chip.waiting, tone: "waiting" }
      : { label: LEDGER_COPY.chip.marked, tone: "neutral" }
    case "released": return { label: LEDGER_COPY.chip.released, tone: "released" }
  }
}

export type CardAction =
  | { kind: "review"; label: string }
  | { kind: "release"; label: string }
  | { kind: "retry"; label: string }
  | { kind: "open"; label: string }
  | null

/** The one primary action on a card. A paper still being marked has none. */
export function primaryAction(p: LedgerPaper): CardAction {
  switch (p.lifecycle) {
    case "review": return { kind: "review", label: LEDGER_COPY.action.review(p.openReviewQuestionCount) }
    case "waiting": return p.batchId && p.link ? { kind: "release", label: LEDGER_COPY.action.release } : null
    case "failed": return { kind: "retry", label: LEDGER_COPY.action.retry }
    case "released":
      if (openPath(p)) return { kind: "open", label: LEDGER_COPY.action.open }
      return p.batchId && !p.attemptId && linkedStudentId(p)
        ? { kind: "release", label: LINK_COPY.tryAgain }
        : null
    case "processing": return null
  }
}

function linkedStudentId(p: LedgerPaper): string | null {
  return p.link?.state === "auto" || p.link?.state === "confirmed" ? p.link.studentId : null
}

/**
 * Where the navigation action goes. Released papers open the student's result; a paper needing review opens its
 * review item (the queue when the item id is not known here); the rest open the detail sheet (null).
 */
export function openPath(p: LedgerPaper): string | null {
  const studentId = linkedStudentId(p)
  if (p.lifecycle === "released" && studentId && p.attemptId) return `/teacher/students/${studentId}/papers/${p.attemptId}`
  if (p.lifecycle === "review") return p.reviewItemId ? `/teacher/review/${p.reviewItemId}` : "/teacher/review"
  return null
}

/** The student line: who the paper belongs to, or what is happening to find out. */
export type PersonLine =
  | { kind: "named"; name: string }
  | { kind: "reading" }
  | { kind: "link" }

export function personLine(p: LedgerPaper): PersonLine {
  const l = p.link
  if (l?.state === "reading") return { kind: "reading" }
  if (l?.studentName && (l.state === "auto" || l.state === "confirmed")) return { kind: "named", name: l.studentName }
  return { kind: "link" }
}

const ID_LIKE = /^(p-[\w-]+|[0-9a-f]{8}-[0-9a-f-]{20,}|[0-9a-f]{16,})$/i
const CODE = /\b\d{4}\/\d{1,2}\b/

/** The paper code ("0625/41") read off its name, for the muted mono tag and the thumbnail tile. */
export function paperCode(p: LedgerPaper): string | null {
  return p.name.match(CODE)?.[0] ?? null
}

/** The paper's own name without internal ids ("Physics 0625/41 · p-proc" reads "Physics 0625/41"). */
export function cleanName(p: LedgerPaper): string {
  return p.name
    .split(" · ")
    .map((s) => s.trim())
    .filter((s) => s !== "" && !ID_LIKE.test(s))
    .join(" · ")
}

const UPLOAD_DATE = /\s+-\s+\d{4}-\d{2}-\d{2}$/
const PAPER_VARIANT = /\bPaper \d+ V\d+\b/

/** The paper's own name without internal ids or its upload date ("Paper 4 V1 Oct/Nov 2024"). */
export function shortName(p: LedgerPaper): string {
  return cleanName(p).replace(UPLOAD_DATE, "")
}

/** Card title: the student when known, otherwise the paper's own short name. */
export function cardTitle(p: LedgerPaper): string {
  const who = personLine(p)
  return who.kind === "named" ? who.name : shortName(p) || LEDGER_COPY.untitled
}

/** A file name (scan_0409.pdf) is drawn in mono, like the preview. */
export function titleIsFile(p: LedgerPaper): boolean {
  return personLine(p).kind !== "named" && /\.\w{2,4}$/.test(cleanName(p))
}

/** "Paper 4 V1", read off a detected paper's name. */
export function paperVariant(p: LedgerPaper): string | null {
  return p.name.match(PAPER_VARIANT)?.[0] ?? null
}

/** The muted tag beside the title: the paper code ("0625/41"), else the paper and variant ("Paper 4 V1"); never what the title already says. */
export function metaTag(p: LedgerPaper, title: string): string | null {
  const tag = paperCode(p) ?? paperVariant(p)
  return tag && !title.includes(tag) ? tag : null
}

/** A paper still being worked on (or stopped) shows where it is; a marked one shows its marks instead. */
export function inFlight(p: LedgerPaper): boolean {
  return p.lifecycle === "processing" || p.lifecycle === "failed"
}

export type StepState = "done" | "active" | "failed" | "idle"

/** Where a paper is in Read, Aligned, Marked, Graded: the index of the step in hand (4 when all are done). */
export function stageIndex(p: LedgerPaper): number {
  if (p.lifecycle === "review" || p.lifecycle === "waiting" || p.lifecycle === "released") return 4
  const s = p.stage?.toLowerCase() ?? ""
  if (/grad/.test(s)) return 3
  if (/mark/.test(s)) return 2
  if (/align|scheme|match/.test(s)) return 1
  if (/read|scan|page|extract/.test(s)) return 0
  if (p.progress && p.progress.total > 0) return 2
  return 0
}

export function stepStates(p: LedgerPaper): StepState[] {
  const at = stageIndex(p)
  return LEDGER_COPY.steps.map((_, i) =>
    i < at ? "done" : i === at ? (p.lifecycle === "failed" ? "failed" : "active") : "idle",
  )
}

/** The live line under the tracker. */
export function trackText(p: LedgerPaper): string {
  const at = stageIndex(p)
  if (p.lifecycle === "failed") return LEDGER_COPY.track.stoppedAt[Math.min(at, 3)]
  if (p.lifecycle === "review") return LEDGER_COPY.track.belowBar(p.openReviewQuestionCount)
  if (at >= 4) return LEDGER_COPY.track.allMarked
  if (at === 2 && p.progress && p.progress.total > 0) return LEDGER_COPY.markingAnswer(p.progress.done, p.progress.total)
  return LEDGER_COPY.track.working[at]
}

export function marksText(p: LedgerPaper): string | null {
  return p.awardedMarks != null && p.maxMarks != null ? `${p.awardedMarks}/${p.maxMarks}` : null
}

export function confidencePct(p: LedgerPaper): number | null {
  return p.confidence == null ? null : Math.round(p.confidence * 100)
}

export function summaryLine(total: number, inProgress: number): string {
  const papers = `${total} ${total === 1 ? "paper" : "papers"}`
  return inProgress > 0 ? `${papers} · ${inProgress} in progress` : papers
}

/** Next-step hint in the sheet. */
export function nextStep(p: LedgerPaper): string | null {
  switch (p.lifecycle) {
    case "review": return LEDGER_COPY.next.review(p.openReviewQuestionCount, p.batchId !== null)
    case "waiting": return p.batchId && p.link ? LEDGER_COPY.next.waiting : LINK_COPY.notShown
    case "released": return p.attemptId && (p.link === null || linkedStudentId(p)) ? LEDGER_COPY.next.released : LINK_COPY.notShown
    default: return null
  }
}
