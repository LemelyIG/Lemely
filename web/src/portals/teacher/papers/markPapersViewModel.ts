import type { PaperKind, PaperSummary } from "@/lib/teacherTypes"
import type { LinkState } from "@/lib/markingTypes"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"

/*
 * The grading ledger's pure view-model. One list in lifecycle order, papers that need the teacher first:
 * processing → needs review → waiting to be released → released. A paper whose review is finished is
 * waiting, not "needs review"; its next step is Release.
 */

export type Lifecycle = "processing" | "review" | "waiting" | "released" | "failed"
export type LedgerTab = "all" | "processing" | "review" | "waiting" | "released"

export interface LedgerLink {
  state: LinkState | null
  studentId: string | null
  studentName: string | null
}

/** The fields the papers list adds for the ledger (`PaperSummaryDTO`). */
export interface LedgerFields {
  lifecycle: Lifecycle
  openReviewCount: number
  batchId: string | null
  link: LedgerLink | null
  stage: string | null
  progress: { done: number; total: number } | null
  uploadedAt: string | null
  attemptId: string | null
}

export type LedgerPaper = PaperSummary & LedgerFields

const FALLBACK: Record<PaperKind, Lifecycle> = {
  queued: "processing",
  processing: "processing",
  failed: "failed",
  review: "review",
  graded: "released",
}

/** A list row with the ledger fields filled in; a server that has not sent them yet falls back to the paper's kind. */
export function asLedgerPaper(p: PaperSummary & Partial<LedgerFields>): LedgerPaper {
  return {
    ...p,
    lifecycle: p.lifecycle ?? FALLBACK[p.kind],
    openReviewCount: p.openReviewCount ?? (p.kind === "review" ? 1 : 0),
    batchId: p.batchId ?? null,
    link: p.link ?? null,
    stage: p.stage ?? null,
    progress: p.progress ?? null,
    uploadedAt: p.uploadedAt ?? null,
    attemptId: p.attemptId ?? null,
  }
}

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
    case "waiting": return { label: LEDGER_COPY.chip.waiting, tone: "waiting" }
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
    case "review": return { kind: "review", label: LEDGER_COPY.action.review(p.openReviewCount) }
    case "waiting": return { kind: "release", label: LEDGER_COPY.action.release }
    case "failed": return { kind: "retry", label: LEDGER_COPY.action.retry }
    case "released": return { kind: "open", label: LEDGER_COPY.action.open }
    case "processing": return null
  }
}

/**
 * Where tapping the paper goes. Released papers open the student's result; a paper needing review opens its
 * review item (the queue when the item id is not known here); the rest open the detail sheet (null).
 */
export function openPath(p: LedgerPaper, reviewItemId?: string | null): string | null {
  if (p.lifecycle === "released" && p.link?.studentId && p.attemptId) return `/teacher/students/${p.link.studentId}/papers/${p.attemptId}`
  if (p.lifecycle === "review") return reviewItemId ? `/teacher/review/${reviewItemId}` : "/teacher/review"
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

/** Card title: the student when known, otherwise the paper's own label. */
export function cardTitle(p: LedgerPaper): string {
  const who = personLine(p)
  return who.kind === "named" ? who.name : p.name
}

export function marksText(p: LedgerPaper): string | null {
  return p.awardedMarks != null && p.maxMarks != null ? `${p.awardedMarks}/${p.maxMarks}` : null
}

export function confidencePct(p: LedgerPaper): number | null {
  return p.confidence == null ? null : Math.round(p.confidence * 100)
}

/** The sentence under the title while a paper is in the pipeline. */
export function progressText(p: LedgerPaper): string | null {
  if (p.lifecycle !== "processing") return null
  if (p.progress && p.progress.total > 0) return LEDGER_COPY.markingAnswer(p.progress.done, p.progress.total)
  return p.stage ?? LEDGER_COPY.inLine
}

export function summaryLine(total: number, inProgress: number): string {
  const papers = `${total} ${total === 1 ? "paper" : "papers"}`
  return inProgress > 0 ? `${papers} · ${inProgress} being marked` : papers
}

/** Next-step hint in the sheet. */
export function nextStep(p: LedgerPaper): string | null {
  switch (p.lifecycle) {
    case "review": return LEDGER_COPY.next.review(p.openReviewCount)
    case "waiting": return LEDGER_COPY.next.waiting
    case "released": return LEDGER_COPY.next.released
    default: return null
  }
}
