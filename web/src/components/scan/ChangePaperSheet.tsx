/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useRef, useState } from "react"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { Input } from "@/components/ui/input"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import type { PaperChoice } from "@/lib/markingTypes"
import { InlineAlert } from "./InlineAlert"
import { ThemedSelect } from "./ThemedSelect"
import { btnPrimary, btnTonal } from "./styles"

const MONTHS: PaperChoice["sessionMonth"][] = ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]

/** A session year is four digits in a plausible range. */
export function validYear(year: number | null | undefined): boolean {
  return typeof year === "number" && year >= 1900 && year <= 2100
}

/** Radix handles Escape on the document before the list's own key handler, so a listbox Escape would close the sheet; keep it open. */
export function keepSheetOnListboxEscape(e: Event): void {
  if ((e.target as Element | null)?.closest?.('[role="listbox"]')) e.preventDefault()
}

export interface SubjectOption { code: string; name: string; papers: { number: number }[] }

/** The form body, apart from the sheet so it renders (and tests) without a portal. */
export function ChangePaperForm({ subjects, initial, onChosen, pending, error, onRetry, loading = false }: {
  subjects: SubjectOption[]
  /** The subject list request is in flight. */
  loading?: boolean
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
  const [step, setStep] = useState(0)
  // Subjects can arrive after the first render; until the saved code matches one, show the first.
  const subject = subjects.find((s) => s.code === choice.subjectCode) ?? subjects[0]
  const subjectCode = subject?.code ?? choice.subjectCode
  const paperNumber = subject?.papers.some((p) => p.number === choice.paperNumber) ? choice.paperNumber : (subject?.papers[0]?.number ?? choice.paperNumber)
  const [announce, setAnnounce] = useState("")
  const heading = useRef<HTMLHeadingElement>(null)
  function go(next: number) {
    setChoice({ ...choice, subjectCode, paperNumber })
    setStep(next)
    setAnnounce(`${titles[next]}. Step ${Math.min(next, 3) + 1} of 4.`)
    requestAnimationFrame(() => heading.current?.focus())
  }
  const titles = ["Choose your subject", "Choose your paper", "Choose your variant", "Choose your session", "Check your choices"]
  const valid = Boolean(subject && subject.papers.some((p) => p.number === paperNumber))
  return (
    <>
      <h3 ref={heading} tabIndex={-1} className="text-xl font-extrabold outline-none">{titles[step]}</h3>
      <span className="sr-only" role="status" aria-live="polite">{announce}</span>
      <div className="flex gap-1.5" aria-hidden>
        {[0, 1, 2, 3].map((n) => <span key={n} className={`h-1 flex-1 rounded-bar ${n <= step ? "bg-primary" : "bg-outline-variant"}`} />)}
      </div>
      <p className="text-sm text-on-surface-variant">{step < 4 ? `Step ${step + 1} of 4 · Subject, paper, variant, then session` : "Check your choices before continuing."}</p>
      {loading ? (
        <div aria-busy="true" className="grid gap-2"><SkeletonBlock className="h-11" /><SkeletonBlock className="h-11" /></div>
      ) : subjects.length === 0 ? (
        <InlineAlert action={onRetry ? { label: "Try again", onClick: onRetry } : undefined}>We couldn’t load the subject list. Check your connection and try again.</InlineAlert>
      ) : (
        <>
          {step === 0 ? <ThemedSelect label="Subject" value={subjectCode} disabled={pending} options={subjects.map((s) => ({ value: s.code, label: `${s.name} · ${s.code}` }))} onChange={(code) => {
            const next = subjects.find((s) => s.code === code)
            setChoice({ ...choice, subjectCode: code, paperNumber: next?.papers[0]?.number ?? 1 })
          }} /> : null}
          {step === 1 ? <ThemedSelect label="Paper" value={String(paperNumber)} disabled={pending} options={(subject?.papers ?? []).map((p) => ({ value: String(p.number), label: `Paper ${p.number}` }))} onChange={(v) => setChoice({ ...choice, paperNumber: Number(v) })} /> : null}
          {step === 2 ? <ThemedSelect label="Variant" value={String(choice.variant)} disabled={pending} options={[1, 2, 3].map((v) => ({ value: String(v), label: `Variant ${v}` }))} onChange={(v) => setChoice({ ...choice, variant: Number(v) })} /> : null}
          {step === 3 ? <div className="grid gap-3"><ThemedSelect label="Session" value={choice.sessionMonth} disabled={pending} options={MONTHS.map((m) => ({ value: m, label: m }))} onChange={(v) => setChoice({ ...choice, sessionMonth: v as PaperChoice["sessionMonth"] })} /><Input label="Year" inputMode="numeric" className="font-mono" value={choice.sessionYear ?? ""} onChange={(e) => {
            const digits = e.target.value.replace(/\D/g, "").slice(0, 4)
            setChoice({ ...choice, sessionYear: digits ? Number(digits) : null })
          }} /></div> : null}
          {step === 4 ? <p className="text-md text-on-surface">{subject?.name} · {subjectCode}<br />Paper {paperNumber} · Variant {choice.variant}<br />{choice.sessionMonth} {choice.sessionYear}</p> : null}
        </>
      )}
      {error ? <InlineAlert>{error}</InlineAlert> : null}
      <button type="button" className={btnPrimary} disabled={pending || loading || !valid || (step >= 3 && choice.sessionMonth !== "Specimen" && !validYear(choice.sessionYear))} onClick={() => step < 4 ? go(step + 1) : onChosen({ ...choice, subjectCode, paperNumber })}>{step < 4 ? "Continue" : "Use this paper"}</button>
      {step > 0 ? <button type="button" className={btnTonal} disabled={pending} onClick={() => go(step - 1)}>Back</button> : null}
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
