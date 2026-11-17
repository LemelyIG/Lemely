/*
 * L11 · every decision the parent Topics screen makes. Rows stay in backend
 * order (W1); filtering only removes rows.
 */
import { parentLoadFailureMessage } from "@/lib/parentOutcome"
import type { ChildWeaknesses, ParentTopic } from "@/lib/parentTypes"
import type { QueryLike } from "./subjectModel"
import { doingLines, monthLabel, subjectTone, type DoingLine } from "./topicCopy"

export const TOPICS_BASIS =
  "Ranked by marks lost on the last 3 papers. Their teachers see the same list."

export type TopicsState =
  | { kind: "loading" }
  | { kind: "error"; heading: string; body: string }
  | { kind: "first-run"; childName: string }
  | { kind: "nothing-weak" }
  | { kind: "ready"; data: ChildWeaknesses }

export function topicsState(q: QueryLike<ChildWeaknesses>): TopicsState {
  if (q.status === "pending") return { kind: "loading" }
  if (q.status === "error") {
    return { kind: "error", heading: "We couldn’t load this", body: parentLoadFailureMessage(q.error) }
  }
  const data = q.data as ChildWeaknesses
  if (data.topics.length === 0) {
    return data.paperCount === 0 ? { kind: "first-run", childName: data.displayName } : { kind: "nothing-weak" }
  }
  return { kind: "ready", data }
}

function subjectsInOrder(topics: ParentTopic[]): { code: string; name: string }[] {
  const seen = new Map<string, string>()
  for (const t of topics) if (!seen.has(t.subjectCode)) seen.set(t.subjectCode, t.subjectName)
  return [...seen].map(([code, name]) => ({ code, name }))
}

export function topicsSub(name: string, topics: ParentTopic[]): string {
  const n = subjectsInOrder(topics).length
  return `${name} · ${n} ${n === 1 ? "subject" : "subjects"}`
}

export interface FilterChip {
  code: string
  label: string
  tone: string | null
}

export function subjectFilters(topics: ParentTopic[]): FilterChip[] {
  const subjects = subjectsInOrder(topics)
  if (subjects.length < 2) return []
  return [
    { code: "all", label: "All", tone: null },
    ...subjects.map((s, i) => ({ code: s.code, label: s.name, tone: subjectTone(i) })),
  ]
}

export function initialFilter(param: string | null, topics: ParentTopic[]): string {
  return param && topics.some((t) => t.subjectCode === param) ? param : "all"
}

export function applyFilter(topics: ParentTopic[], code: string): ParentTopic[] {
  return code === "all" ? topics : topics.filter((t) => t.subjectCode === code)
}

export function nothingToRank(childName: string): { heading: string; body: string } {
  return {
    heading: "Nothing to rank yet",
    body: `Topics costing ${childName} marks show up here after their first marked paper.`,
  }
}

export interface SheetModel {
  title: string
  sub: string
  losses: { key: string; label: string; lost: number; width: number }[]
  doingHeading: string
  doing: DoingLine[]
  nothingDoing: string
}

export function sheetModel(topic: ParentTopic, childName: string, now: Date): SheetModel {
  const top = Math.max(1, ...topic.papers.map((p) => p.lostMarks))
  const marks = topic.lostMarks === 1 ? "mark" : "marks"
  const basis = topic.basisPapers === 1 ? "the last paper" : `the last ${topic.basisPapers} papers`
  return {
    title: topic.topic,
    sub: `${topic.subjectName} · −${topic.lostMarks} ${marks} on ${basis}`,
    losses: topic.papers.map((p) => ({
      key: `${p.paperId}-${p.recordedAt}`,
      label: `${p.paperId} · ${monthLabel(p.recordedAt)}`,
      lost: p.lostMarks,
      width: Math.round((p.lostMarks / top) * 100),
    })),
    doingHeading: `What ${childName} is doing`,
    doing: doingLines(topic.doing, topic.topic, now),
    nothingDoing: "Nothing yet",
  }
}
