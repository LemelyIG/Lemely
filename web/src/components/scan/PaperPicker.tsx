/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { Input } from "@/components/ui/input"
import type { PaperChoice } from "@/lib/markingTypes"
import type { CatalogueSubject } from "@/lib/referenceTypes"
import { validYear } from "@/lib/scan/paperChoice"
import { InlineAlert } from "./InlineAlert"
import { ThemedSelect } from "./ThemedSelect"
import { btnPrimary, btnQuiet } from "./styles"

const MONTHS: PaperChoice["sessionMonth"][] = ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]

/**
 * The sessions a student can choose for a subject: the server's list for its board (`CatalogueSubject.sessionMonths`).
 * Cambridge gets its four; a Pearson subject also gets "January", so a misread or blank cover can be corrected by hand
 * to a January 2019-2023 sitting. Without a list from the server, Cambridge's four.
 */
export function sessionMonthsFor(subject: Pick<SubjectOption, "sessionMonths"> | undefined): PaperChoice["sessionMonth"][] {
  return (subject?.sessionMonths?.length ? subject.sessionMonths : MONTHS) as PaperChoice["sessionMonth"][]
}

export interface SubjectOption {
  code: string
  name: string
  papers: { number: number }[]
  /** The session labels the server offers for this subject's board; Cambridge's four when absent. */
  sessionMonths?: readonly string[]
}

/** The picker's subject list from `GET /api/reference`. A subject with no `sessionMonths` (a new page on an old API mid-deploy) gets Cambridge's four from `sessionMonthsFor`. */
export function toSubjectOptions(subjects: readonly CatalogueSubject[] | undefined): SubjectOption[] {
  return (subjects ?? []).map((s) => ({ code: s.code, name: s.name, papers: s.papers.map((p) => ({ number: p.number })), sessionMonths: s.sessionMonths?.map((m) => m.label) }))
}

export interface PaperPickerProps {
  subjects: SubjectOption[]
  /** The subject list request is in flight. */
  loading?: boolean
  /** What detection found: every row starts on it, so the student changes only the wrong one. */
  initial: PaperChoice | null
  onChosen: (choice: PaperChoice) => void
  onCancel: () => void
  pending: boolean
  error: string | null
  /** Offered when the subject list failed to load. */
  onRetry?: () => void
}

/**
 * "No, change it", in place: the paper card turns into the picker where it stands, and the pages stay in view,
 * marked as kept. Four themed lists and a year, one Use this paper, and a way out that changes nothing.
 * It renders the card and its two buttons; the screen puts the buttons at its foot.
 */
export function PaperPicker({ subjects, loading = false, initial, onChosen, onCancel, pending, error, onRetry, kept }: PaperPickerProps & {
  /** The pages that stay with the scan: how many, and their thumbnails for the line under the card. */
  kept: { count: number; thumbs: string[] }
}) {
  const [choice, setChoice] = useState<PaperChoice>(
    initial ?? { subjectCode: subjects[0]?.code ?? "", paperNumber: subjects[0]?.papers[0]?.number ?? 1, variant: 1, sessionMonth: "May/June", sessionYear: new Date().getFullYear() },
  )
  // Subjects can arrive after the first render; until the saved code matches one, show the first.
  const subject = subjects.find((s) => s.code === choice.subjectCode) ?? subjects[0]
  const subjectCode = subject?.code ?? choice.subjectCode
  const paperNumber = subject?.papers.some((p) => p.number === choice.paperNumber) ? choice.paperNumber : (subject?.papers[0]?.number ?? choice.paperNumber)
  // A session the subject does not offer (a January left over from a misread Cambridge cover) falls back to its first.
  const months = sessionMonthsFor(subject)
  const sessionMonth = months.includes(choice.sessionMonth) ? choice.sessionMonth : months[0]
  const needsYear = sessionMonth !== "Specimen"
  const yearBad = needsYear && !validYear(choice.sessionYear)
  const valid = Boolean(subject && subject.papers.some((p) => p.number === paperNumber)) && !yearBad
  return (
    <>
      <section
        id="paper-picker"
        tabIndex={-1}
        aria-labelledby="paper-picker-title"
        className="grid gap-3 rounded-sheet bg-surface-container-lowest p-4.5 outline-none ring-2 ring-primary motion-safe:animate-[lm-in_var(--dur-slow)_var(--ease-out)_both] tablet:p-5.5"
      >
        <h2 id="paper-picker-title" className="text-xl font-extrabold">Choose your paper</h2>
        <p className="-mt-1.5 text-sm text-on-surface-variant">Change whatever we got wrong.</p>
        {loading ? (
          <div aria-busy="true" className="grid gap-2"><SkeletonBlock className="h-11" /><SkeletonBlock className="h-11" /><SkeletonBlock className="h-11" /></div>
        ) : subjects.length === 0 ? (
          <InlineAlert action={onRetry ? { label: "Try again", onClick: onRetry } : undefined}>We couldn’t load the subject list. Check your connection and try again.</InlineAlert>
        ) : (
          <div className="grid gap-3">
            <ThemedSelect label="Subject" value={subjectCode} disabled={pending} options={subjects.map((s) => ({ value: s.code, label: `${s.name} · ${s.code}` }))} onChange={(code) => {
              const next = subjects.find((s) => s.code === code)
              setChoice({ ...choice, subjectCode: code, paperNumber: next?.papers[0]?.number ?? 1 })
            }} />
            <div className="grid grid-cols-2 items-start gap-3">
              <ThemedSelect label="Paper" value={String(paperNumber)} disabled={pending} options={(subject?.papers ?? []).map((p) => ({ value: String(p.number), label: `Paper ${p.number}` }))} onChange={(v) => setChoice({ ...choice, paperNumber: Number(v) })} />
              <ThemedSelect label="Variant" value={String(choice.variant)} disabled={pending} options={[1, 2, 3].map((v) => ({ value: String(v), label: `Variant ${v}` }))} onChange={(v) => setChoice({ ...choice, variant: Number(v) })} />
            </div>
            <div className="grid grid-cols-2 items-start gap-3">
              <ThemedSelect label="Session" value={sessionMonth} disabled={pending} options={months.map((m) => ({ value: m, label: m }))} onChange={(v) => setChoice({ ...choice, sessionMonth: v as PaperChoice["sessionMonth"] })} />
              <Input label="Year" inputMode="numeric" className="min-h-11 font-mono" value={choice.sessionYear ?? ""} disabled={pending} onChange={(e) => {
                const digits = e.target.value.replace(/\D/g, "").slice(0, 4)
                setChoice({ ...choice, sessionYear: digits ? Number(digits) : null })
              }} />
            </div>
            {yearBad ? <InlineAlert tone="info">Enter a four-digit year, such as 2024.</InlineAlert> : null}
          </div>
        )}
        {error ? <InlineAlert>{error}</InlineAlert> : null}
      </section>
      {/* The wide screen shows the kept pages in their own panel, so this line is for a phone. */}
      <div className="flex items-center gap-3 rounded-inner bg-primary-container px-3 py-2.5 text-primary tablet:hidden">
        <span className="flex flex-none" aria-hidden="true">
          {kept.thumbs.slice(0, 3).map((src, i) => (
            <img key={`${i}-${src}`} src={src} alt="" className="-me-2.5 aspect-3/4 w-7.5 rounded-xs object-cover object-top ring-2 ring-primary-container last:me-0" />
          ))}
        </span>
        <p className="flex-1 text-sm font-bold leading-snug">{kept.count === 1 ? "Your page stays with this scan." : `Your ${kept.count} pages stay with this scan.`}</p>
      </div>
      <div className="relative mt-auto grid gap-2 bg-surface tablet:bg-transparent">
        <button type="button" className={btnPrimary} disabled={pending || loading || !valid} onClick={() => onChosen({ ...choice, subjectCode, paperNumber, sessionMonth })}>Use this paper</button>
        <button type="button" className={btnQuiet} disabled={pending} onClick={onCancel}>Cancel</button>
      </div>
    </>
  )
}
