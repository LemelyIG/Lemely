/*
 * L3 result screen decisions (mock frames ZF and DZ). The not-submitted and
 * marking split mirrors the old `practiceResultView` exactly (K37, K38), so
 * that function can be deleted from practiceData.ts.
 */
import { formatQuestionTopic } from "@/components/quiz/quizTakerData"
import type { BinnyMood } from "@/components/redesign"
import type { PracticeFilterSet, PracticeResult } from "@/lib/practiceTypes"
import type { PracticeMastery, PracticeSummary } from "@/lib/practiceRunTypes"

/* Mock grid: Work on 0–60, Getting there 60–75, Secure 75–100 (`.lv3t` 60fr 15fr 25fr).
   Must match F1's TopicState and L2's chips. See Needs user decision 8. */
export const MASTERY_THRESHOLDS = { getting: 0.6, secure: 0.75 } as const
export type MasteryLevel = "work" | "getting" | "secure"
export const MASTERY_LABEL: Record<MasteryLevel, string> = { work: "Work on", getting: "Getting there", secure: "Secure" }

export function masteryLevel(ratio: number): MasteryLevel {
  if (ratio >= MASTERY_THRESHOLDS.secure) return "secure"
  if (ratio >= MASTERY_THRESHOLDS.getting) return "getting"
  return "work"
}

export interface MasteryView {
  beforePct: number | null
  afterPct: number
  level: MasteryLevel
  label: string
  hint: { lead: string; strong: string; tail: string }
  aria: string
}

export function masteryView(m: PracticeMastery | null): MasteryView | null {
  if (!m) return null
  const topic = formatQuestionTopic(m.topic)
  const afterPct = Math.round(m.after * 100)
  const beforePct = m.before === null ? null : Math.round(m.before * 100)
  const level = masteryLevel(m.after)
  const label = MASTERY_LABEL[level]
  const hint =
    level === "secure"
      ? { lead: `${topic} is `, strong: "Secure", tail: "." }
      : level === "getting"
        ? { lead: `${topic} is now `, strong: "Getting there", tail: `. ${Math.ceil(MASTERY_THRESHOLDS.secure * 100 - afterPct)}% more and it's secure.` }
        : { lead: "", strong: "", tail: `${Math.ceil(MASTERY_THRESHOLDS.getting * 100 - afterPct)}% more and ${topic} is getting there.` }
  const aria = beforePct === null ? `${topic} is at ${afterPct}%, ${label}` : `${topic} went from ${beforePct}% to ${afterPct}%, now ${label}`
  return { beforePct, afterPct, level, label, hint, aria }
}

export interface AnswerRowView {
  questionRef: string
  position: number
  title: string
  sub: string | null
  mark: string
  tone: "full" | "part" | "zero"
}

export type ResultPrimary =
  | { type: "create"; label: string; request: PracticeFilterSet }
  | { type: "plan"; label: string; to: string }

export type PracticeResultScreen =
  | { kind: "not_submitted" }
  | { kind: "marking" }
  | {
      kind: "marked"
      hero: { title: string; sub: string; mood: BinnyMood; awarded: number; max: number }
      gains: { marks: { value: number; label: string }; xp: number | null; today: [number, number, number]; todayLabel: string } | null
      mastery: MasteryView | null
      answers: AnswerRowView[]
      primary: ResultPrimary
      again: { label: string; request: PracticeFilterSet } | null
    }

function setRequest(subjectCode: string, count: number, topics: string[]): PracticeFilterSet {
  return { subjectCode, count, topics, weakTopicsOnly: false, difficultyBands: [], source: null }
}

export function practiceResultScreen(
  result: PracticeResult,
  summary: PracticeSummary | undefined,
  subjectName: string,
): PracticeResultScreen {
  if (!result.marked || result.awardedMarks === null || result.maximumMarks === null) {
    return result.submissionStatus === "not_started" || result.submissionStatus === "in_progress"
      ? { kind: "not_submitted" }
      : { kind: "marking" }
  }
  const a = result.awardedMarks
  const m = result.maximumMarks
  const topicName = summary?.focusTopic ? formatQuestionTopic(summary.focusTopic) : subjectName
  const target = summary?.marksToWin ?? null
  const back = summary?.marksBack ?? null
  const ratio = m > 0 ? a / m : 0
  const mood: BinnyMood = a === 0 ? "open" : ratio >= 0.7 ? "happy" : ratio >= 0.4 ? "wink" : "open"
  const title = target !== null && back !== null ? (back > 0 ? `${back} of ${target} back` : "Round one done") : `${a} of ${m} marks`
  const combo = summary && summary.bestCombo >= 2 ? ` · best combo ×${summary.bestCombo}` : ""

  const gains = summary
    ? (() => {
        const today: [number, number, number] = [summary.today.practice ? 1 : 0, summary.today.flashcards ? 1 : 0, summary.today.paper ? 1 : 0]
        return {
          marks: target !== null && back !== null ? { value: back, label: "marks back" } : { value: a, label: "marks" },
          xp: summary.xpAwarded > 0 ? summary.xpAwarded : null,
          today,
          todayLabel: `Today ${today.reduce((s, n) => s + n, 0)} of 3`,
        }
      })()
    : null

  const answers: AnswerRowView[] = result.questions.map((q) => ({
    questionRef: q.questionRef,
    position: q.position,
    title: q.topic ? formatQuestionTopic(q.topic) : "Unknown topic",
    sub: q.needsTeacherReview ? "Teacher will check this one" : null,
    mark: `${q.awardedMarks}/${q.totalMarks}`,
    tone: q.awardedMarks >= q.totalMarks ? "full" : q.awardedMarks > 0 ? "part" : "zero",
  }))

  const count = summary?.questionCount ?? result.questions.length
  const primary: ResultPrimary = summary?.nextTopic
    ? {
        type: "create",
        label: `Next: ${formatQuestionTopic(summary.nextTopic.topic)} · +${summary.nextTopic.marksLost} marks`,
        request: setRequest(result.subjectCode, count, [summary.nextTopic.topic]),
      }
    : { type: "plan", label: "See your study plan", to: `/student/plan/${result.subjectCode}` }

  return {
    kind: "marked",
    hero: { title, sub: `You scored ${a} of ${m} on ${topicName}${combo}`, mood, awarded: a, max: m },
    gains,
    mastery: masteryView(summary?.mastery ?? null),
    answers,
    primary,
    again:
      summary && summary.includedTopics.length > 0
        ? { label: `Try ${topicName} again`, request: setRequest(result.subjectCode, count, summary.includedTopics) }
        : null,
  }
}
