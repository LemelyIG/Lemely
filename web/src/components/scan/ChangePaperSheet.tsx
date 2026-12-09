/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { Input } from "@/components/ui/input"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import type { PaperChoice } from "@/lib/markingTypes"
import type { CatalogueSubject } from "@/lib/referenceTypes"
import { InlineAlert } from "./InlineAlert"
import { ThemedSelect } from "./ThemedSelect"
import { btnPrimary } from "./styles"

const MONTHS: PaperChoice["sessionMonth"][] = ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]

/**
 * The sessions a student can choose for a subject: the server's list for its board (`CatalogueSubject.sessionMonths`).
 * Cambridge gets its four; a Pearson subject also gets "January", so a misread or blank cover can be corrected by hand
 * to a January 2019-2023 sitting. Without a list from the server, Cambridge's four.
 */
export function sessionMonthsFor(subject: Pick<SubjectOption, "sessionMonths"> | undefined): PaperChoice["sessionMonth"][] {
  return (subject?.sessionMonths?.length ? subject.sessionMonths : MONTHS) as PaperChoice["sessionMonth"][]
}

/** A session year is four digits in a plausible range. */
export function validYear(year: number | null | undefined): boolean {
  return typeof year === "number" && year >= 1900 && year <= 2100
}

/** Radix handles Escape on the document before the list's own key handler, so a listbox Escape would close the sheet; keep it open. */
export function keepSheetOnListboxEscape(e: Event): void {
  if ((e.target as Element | null)?.closest?.('[role="listbox"]')) e.preventDefault()
}

export interface SubjectOption {
  code: string
  name: string
  papers: { number: number }[]
  /** The session labels the server offers for this subject's board; Cambridge's four when absent. */
  sessionMonths?: readonly string[]
}

/** The sheet's subject list from `GET /api/reference`. A subject with no `sessionMonths` (a new page on an old API mid-deploy) gets Cambridge's four from `sessionMonthsFor`. */
export function toSubjectOptions(subjects: readonly CatalogueSubject[] | undefined): SubjectOption[] {
  return (subjects ?? []).map((s) => ({ code: s.code, name: s.name, papers: s.papers.map((p) => ({ number: p.number })), sessionMonths: s.sessionMonths?.map((m) => m.label) }))
}

/** The form body, apart from the sheet so it renders (and tests) without a portal. */
export function ChangePaperForm({ subjects, initial, onChosen, pending, error, onRetry, loading = false }: {
  subjects: SubjectOption[]
  /** The subject list request is in flight. */
  loading?: boolean
  /** What detection found: every row starts on it, so the student changes only the wrong one. */
  initial: PaperChoice | null
  onChosen: (choice: PaperChoice) => void
  pending: boolean
  error: string | null
  /** Offered when the subject list failed to load. */
  onRetry?: () => void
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
      <h3 className="text-xl font-extrabold">Choose your paper</h3>
      <p className="text-sm text-on-surface-variant">Change whatever we got wrong.</p>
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
      <button type="button" className={btnPrimary} disabled={pending || loading || !valid} onClick={() => onChosen({ ...choice, subjectCode, paperNumber, sessionMonth })}>Use this paper</button>
    </>
  )
}

/** "No, change it": pick the right paper when detection got it wrong. */
export function ChangePaperSheet({ open, onOpenChange, subjects, initial, onChosen, pending, error, onRetry, loading }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  subjects: SubjectOption[]
  initial: PaperChoice | null
  onChosen: (choice: PaperChoice) => void
  pending: boolean
  error: string | null
  onRetry?: () => void
  loading?: boolean
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="bottom" onEscapeKeyDown={keepSheetOnListboxEscape} className="mx-auto grid gap-3 rounded-t-sheet px-4 pb-[calc(28px+env(safe-area-inset-bottom))] pt-2.5 sm:max-w-[520px]">
        <SheetTitle className="sr-only">Choose your paper</SheetTitle>
        <SheetDescription className="sr-only">Choose the subject, paper, variant and session.</SheetDescription>
        <ChangePaperForm subjects={subjects} initial={initial} onChosen={onChosen} pending={pending} error={error} onRetry={onRetry} loading={loading} />
      </SheetContent>
    </Sheet>
  )
}
