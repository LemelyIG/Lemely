/*
 * L11 · the words the parent topic rows, sheet and side panel use. Pure, so
 * vitest (node environment) pins every copy pick. Dates read in the viewer's
 * local time: "due Friday" means the parent's Friday.
 */
import type { Trend } from "@/components/redesign"
import type { ParentTopic, TopicDoing } from "@/lib/parentTypes"

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
const DAY_MS = 86_400_000
const TONES = ["bg-grade-a", "bg-primary", "bg-tertiary"] as const

export function monthLabel(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? "" : MONTHS[d.getMonth()]
}

export function timesWord(n: number): string {
  if (n === 1) return "once"
  if (n === 2) return "twice"
  return `${n} times`
}

function dayStart(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
}

function shortDate(d: Date): string {
  return `${d.getDate()} ${MONTHS[d.getMonth()]}`
}

export function dueWords(dueIso: string | null, now: Date): string | null {
  if (!dueIso) return null
  const due = new Date(dueIso)
  if (Number.isNaN(due.getTime())) return null
  const days = Math.round((dayStart(due) - dayStart(now)) / DAY_MS)
  if (days < 0) return `was due ${shortDate(due)}`
  if (days === 0) return "due today"
  if (days === 1) return "due tomorrow"
  if (days < 7) return `due ${WEEKDAYS[due.getDay()]}`
  return `due ${shortDate(due)}`
}

export function practiceLine(doing: TopicDoing, withMarks: boolean): string | null {
  if (doing.practisedThisWeek < 1) return null
  const line = `Practised ${timesWord(doing.practisedThisWeek)} this week`
  return withMarks && doing.practiceMaximum > 0
    ? `${line} · ${doing.practiceAwarded} of ${doing.practiceMaximum} back`
    : line
}

const PLAN_LINE = "In this week’s plan"

function flashcardsLine(doing: TopicDoing): string | null {
  if (doing.flashcardsDue < 1) return null
  return `${doing.flashcardsDue} ${doing.flashcardsDue === 1 ? "flashcard" : "flashcards"} due`
}

function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** The one line a ranked row shows under its title. */
export function rowDoing(doing: TopicDoing, now: Date = new Date()): string {
  const practice = practiceLine(doing, false)
  if (practice) return practice
  if (doing.inPlanThisWeek) return PLAN_LINE
  const cards = flashcardsLine(doing)
  if (cards) return cards
  if (doing.assignment) {
    const due = dueWords(doing.assignment.dueAt, now)
    return due ? capitalise(due) : "Set by their teacher"
  }
  return "Nothing yet"
}

export interface DoingLine {
  kind: "practice" | "plan" | "flashcards" | "assigned"
  text: string
}

/** Every signal for the sheet and side panel. Empty means "Nothing yet". */
export function doingLines(doing: TopicDoing, topic: string, now: Date): DoingLine[] {
  const lines: DoingLine[] = []
  const practice = practiceLine(doing, true)
  if (practice) lines.push({ kind: "practice", text: practice })
  if (doing.inPlanThisWeek) lines.push({ kind: "plan", text: PLAN_LINE })
  const cards = flashcardsLine(doing)
  if (cards) lines.push({ kind: "flashcards", text: cards })
  if (doing.assignment) {
    const who = doing.assignment.teacherName ?? "Their teacher"
    const due = dueWords(doing.assignment.dueAt, now)
    lines.push({
      kind: "assigned",
      text: due ? `${who} set a ${topic} set, ${due}` : `${who} set a ${topic} set`,
    })
  }
  return lines
}

export function topicKey(t: Pick<ParentTopic, "subjectCode" | "topic">): string {
  return `${t.subjectCode}::${t.topic}`
}

export interface RankRowModel {
  key: string
  rank: number
  title: string
  sub: string
  marksLost: number
  trend: Trend
  assigned: boolean
  bar?: number
  subjectCode: string
  subjectName: string
  topic: string
}

export function rankRows(
  topics: ParentTopic[],
  opts: { withSubject: boolean; withBar: boolean; limit?: number; now?: Date },
): RankRowModel[] {
  const list = opts.limit === undefined ? topics : topics.slice(0, opts.limit)
  const top = Math.max(1, ...list.map((t) => t.lostMarks))
  return list.map((t, i) => {
    const doing = rowDoing(t.doing, opts.now)
    return {
      key: topicKey(t),
      rank: i + 1,
      title: t.topic,
      sub: opts.withSubject ? `${t.subjectName} · ${doing}` : doing,
      marksLost: t.lostMarks,
      trend: t.trend,
      assigned: t.doing.assignment !== null,
      bar: opts.withBar ? t.lostMarks / top : undefined,
      subjectCode: t.subjectCode,
      subjectName: t.subjectName,
      topic: t.topic,
    }
  })
}

export function subjectTone(index: number): (typeof TONES)[number] {
  return TONES[index % TONES.length]
}
