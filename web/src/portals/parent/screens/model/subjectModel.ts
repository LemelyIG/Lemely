/*
 * L11 · every decision the parent subject screen makes, as pure functions.
 * The screen picks a state from `subjectState` and renders the strings and
 * numbers these return; it decides nothing itself.
 */
import { MagnifyingGlass, Scan, ChartBar } from "@phosphor-icons/react"
import { ApiError } from "@/lib/api"
import { parentLoadFailureMessage } from "@/lib/parentOutcome"
import type { PaperSeries, SubjectDetail } from "@/lib/parentTypes"
import type { RankRowProps } from "@/components/redesign"
import { parentPaperPath } from "./parentPaths"
import { monthLabel, rankRows, type RankRowModel } from "./topicCopy"

export const PAPERS_FOLDED = 3
export const TOPICS_ON_SUBJECT = 4

/** "a" or "an" by the letter's spoken name (A, A*, E, F take "an"). Moved from SubjectDetail.tsx. */
export function gradeArticle(grade: string): "a" | "an" {
  return /^[AEF]/.test(grade.trim()) ? "an" : "a"
}

export interface QueryLike<T> {
  status: "pending" | "error" | "success"
  data?: T
  error?: unknown
}

export type SubjectState =
  | { kind: "loading" }
  | { kind: "error"; heading: string; body: string }
  | { kind: "first-run"; childName: string; subjectName: string }
  | { kind: "ready"; detail: SubjectDetail }

/** The backend's 404 for a child with no marked papers in this subject; the screen answers it with the first-run walkthrough. */
export function isFirstRunError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 404 &&
    typeof error.detail === "string" &&
    error.detail.startsWith("No papers for subject")
  )
}

export function subjectState(
  q: QueryLike<SubjectDetail>,
  ctx: { childName: string; childKnown: boolean; subjectName: string },
): SubjectState {
  if (q.status === "pending") return { kind: "loading" }
  if (q.status === "error") {
    if (ctx.childKnown && isFirstRunError(q.error)) {
      return { kind: "first-run", childName: ctx.childName, subjectName: ctx.subjectName }
    }
    return {
      kind: "error",
      heading: "We couldn’t load this subject",
      body: parentLoadFailureMessage(q.error),
    }
  }
  return { kind: "ready", detail: q.data as SubjectDetail }
}

export interface SummaryLine {
  predicted: string
  target: string | null
  papers: string
}

export function summaryLine(d: SubjectDetail): SummaryLine {
  const n = d.papers.length
  return { predicted: d.predictedGrade, target: d.targetGrade, papers: n === 1 ? "1 paper" : `${n} papers` }
}

export function seriesTabs(d: SubjectDetail): { paperNumber: number; label: string }[] {
  return d.series.map((s) => ({ paperNumber: s.paperNumber, label: `Paper ${s.paperNumber}` }))
}

export interface StepsModel {
  /** Raw percentages: StepsPath scales them against `goalPct` itself. */
  papers: { id: string; label: string; grade: string; pct: number; caption: string }[]
  goal: string
  goalPct?: number
  goalCaption?: string
  goalNote?: string
  ariaLabel: string
}

export function stepsModel(series: PaperSeries, goalGrade: string): StepsModel {
  const last = series.points.at(-1)
  const hasGoal = series.goalLine !== null && series.maximumMarks > 0
  const toGo = hasGoal && last ? Math.max((series.goalLine as number) - last.awardedMarks, 0) : null
  const goalNote = toGo === null ? undefined : toGo === 0 ? "Goal reached" : `${toGo} to go`
  const spoken = series.points
    .map((p) => `${p.grade}, ${p.awardedMarks} out of ${p.maximumMarks} in ${monthLabel(p.recordedAt)}`)
    .join("; ")
  const goalSentence =
    !hasGoal || toGo === null
      ? ""
      : toGo === 0
        ? ` ${goalGrade} line ${series.goalLine}. Goal reached.`
        : ` ${goalGrade} line ${series.goalLine}, ${toGo} ${toGo === 1 ? "mark" : "marks"} to go.`
  const goalBase = hasGoal ? `${series.goalLine}/${series.maximumMarks} · ${goalGrade} line` : undefined
  return {
    papers: series.points.map((p) => ({
      id: `${p.paperId}-${p.recordedAt}`,
      label: monthLabel(p.recordedAt),
      grade: p.grade,
      pct: p.maximumMarks > 0 ? (p.awardedMarks / p.maximumMarks) * 100 : 0,
      caption: `${p.awardedMarks}/${p.maximumMarks}`,
    })),
    goal: goalGrade,
    goalPct: hasGoal ? ((series.goalLine as number) / series.maximumMarks) * 100 : undefined,
    goalCaption: goalBase && (goalNote ? `${goalBase} · ${goalNote}` : goalBase),
    goalNote,
    ariaLabel: `Paper ${series.paperNumber}: ${spoken}.${goalSentence}`,
  }
}

export interface TrendLine {
  article: "a" | "an"
  grade: string
  change: string | null
}

export function trendLine(series: PaperSeries): TrendLine | null {
  const first = series.points[0]
  const last = series.points.at(-1)
  if (!first || !last) return null
  let change: string | null = null
  if (series.points.length > 1) {
    const delta = last.awardedMarks - first.awardedMarks
    const since = monthLabel(first.recordedAt)
    const marks = (n: number) => `${n} ${n === 1 ? "mark" : "marks"}`
    change =
      delta > 0
        ? `up ${marks(delta)} since ${since}`
        : delta < 0
          ? `down ${marks(-delta)} since ${since}`
          : `level since ${since}`
  }
  return { article: gradeArticle(last.grade), grade: last.grade, change }
}

export function subjectTopicRows(d: SubjectDetail, now?: Date): RankRowModel[] {
  return rankRows(d.topics, { withSubject: false, withBar: true, limit: TOPICS_ON_SUBJECT, now })
}

/** Exactly the props RankRow takes, so the screen never spreads the model's extra fields. */
export function rankRowProps(m: RankRowModel): RankRowProps {
  return { rank: m.rank, title: m.title, sub: m.sub, marksLost: m.marksLost, trend: m.trend, assigned: m.assigned, bar: m.bar }
}

export interface PaperRowModel {
  key: string
  grade: string
  title: string
  sub: string
  /** The paper's own read-only result screen; absent for a paper with no attempt, which has no result to open. */
  href?: string
}

export function paperRows(
  d: SubjectDetail,
  expanded: boolean,
): { rows: PaperRowModel[]; moreLabel: string | null } {
  const all = d.papers.map((p) => ({
    key: `${p.paperId}-${p.recordedAt}`,
    grade: p.grade,
    title: p.paperId,
    sub: `${p.marks} · ${monthLabel(p.recordedAt)}`,
    href: p.attemptId ? parentPaperPath(d.childId, p.attemptId) : undefined,
  }))
  const folded = !expanded && all.length > PAPERS_FOLDED
  return {
    rows: folded ? all.slice(0, PAPERS_FOLDED) : all,
    moreLabel: folded ? `All ${all.length}` : null,
  }
}

export function sparseBasis(subjectName: string): string {
  return `Based on the one paper they’ve had marked in ${subjectName} so far. More papers make this steadier.`
}

export function firstRunBasis(subjectName: string, childName: string): string {
  return `No marked papers in ${subjectName} yet. Each paper ${childName} scans adds a bar here.`
}

export function nothingWeakCopy(subjectName: string): string {
  return `Nothing stands out as a weak topic in ${subjectName} yet.`
}

export function firstRunSteps(subjectName: string, childName: string) {
  return [
    { icon: Scan, title: `${childName} scans a paper in ${subjectName}`, body: "Any past paper, from a phone." },
    { icon: MagnifyingGlass, title: "Lemely marks it", body: "Every question, in about two minutes." },
    { icon: ChartBar, title: "You see the path", body: "Grade, topics costing marks, and papers." },
  ]
}
