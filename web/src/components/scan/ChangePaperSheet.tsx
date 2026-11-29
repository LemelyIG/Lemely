import { useState } from "react"
import { Input } from "@/components/ui/input"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import type { PaperChoice } from "@/lib/markingTypes"
import { InlineAlert } from "./InlineAlert"
import { ThemedSelect } from "./ThemedSelect"
import { btnPrimary, btnTonal } from "./styles"

const MONTHS: PaperChoice["sessionMonth"][] = ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]

export interface SubjectOption { code: string; name: string; papers: { number: number }[] }

/** The form body, apart from the sheet so it renders (and tests) without a portal. */
export function ChangePaperForm({ subjects, initial, onChosen, pending, error, onRetry }: {
  subjects: SubjectOption[]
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
  const subject = subjects.find((s) => s.code === choice.subjectCode)
  const titles = ["Choose your subject", "Choose your paper", "Choose your variant", "Choose your session", "Check your choices"]
  const valid = Boolean(subject && subject.papers.some((p) => p.number === choice.paperNumber))
  return (
    <>
      <h3 className="text-xl font-extrabold">{titles[step]}</h3>
      <div className="flex gap-1.5" aria-hidden>
        {[0, 1, 2, 3].map((n) => <span key={n} className={`h-1 flex-1 rounded-bar ${n <= step ? "bg-primary" : "bg-outline-variant"}`} />)}
      </div>
      <p className="text-sm text-on-surface-variant">{step < 4 ? `Step ${step + 1} of 4 · Subject, paper, variant, then session` : "Check your choices before continuing."}</p>
      {subjects.length === 0 ? (
        <InlineAlert action={onRetry ? { label: "Try again", onClick: onRetry } : undefined}>We couldn’t load the subject list. Check your connection and try again.</InlineAlert>
      ) : (
        <>
          {step === 0 ? <ThemedSelect label="Subject" value={choice.subjectCode} options={subjects.map((s) => ({ value: s.code, label: `${s.name} · ${s.code}` }))} onChange={(code) => {
            const next = subjects.find((s) => s.code === code)
            setChoice({ ...choice, subjectCode: code, paperNumber: next?.papers[0]?.number ?? 1 })
          }} /> : null}
          {step === 1 ? <ThemedSelect label="Paper" value={String(choice.paperNumber)} options={(subject?.papers ?? []).map((p) => ({ value: String(p.number), label: `Paper ${p.number}` }))} onChange={(v) => setChoice({ ...choice, paperNumber: Number(v) })} /> : null}
          {step === 2 ? <ThemedSelect label="Variant" value={String(choice.variant)} options={[1, 2, 3].map((v) => ({ value: String(v), label: `Variant ${v}` }))} onChange={(v) => setChoice({ ...choice, variant: Number(v) })} /> : null}
          {step === 3 ? <div className="grid gap-3"><ThemedSelect label="Session" value={choice.sessionMonth} options={MONTHS.map((m) => ({ value: m, label: m }))} onChange={(v) => setChoice({ ...choice, sessionMonth: v as PaperChoice["sessionMonth"] })} /><Input label="Year" inputMode="numeric" className="font-mono" value={choice.sessionYear ?? ""} onChange={(e) => {
            const digits = e.target.value.replace(/\D/g, "").slice(0, 4)
            setChoice({ ...choice, sessionYear: digits ? Number(digits) : null })
          }} /></div> : null}
          {step === 4 ? <p className="text-md text-on-surface">{subject?.name} · {choice.subjectCode}<br />Paper {choice.paperNumber} · Variant {choice.variant}<br />{choice.sessionMonth} {choice.sessionYear}</p> : null}
        </>
      )}
      {error ? <InlineAlert>{error}</InlineAlert> : null}
      <button type="button" className={btnPrimary} disabled={pending || !valid || (step >= 3 && choice.sessionMonth !== "Specimen" && (!choice.sessionYear || choice.sessionYear < 1000))} onClick={() => step < 4 ? setStep(step + 1) : onChosen(choice)}>{step < 4 ? "Continue" : "Use this paper"}</button>
      {step > 0 ? <button type="button" className={btnTonal} disabled={pending} onClick={() => setStep(step - 1)}>Back</button> : null}
    </>
  )
}

/** "No, change it": pick the right paper when detection got it wrong. */
export function ChangePaperSheet({ open, onOpenChange, subjects, initial, onChosen, pending, error, onRetry }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  subjects: SubjectOption[]
  initial: PaperChoice | null
  onChosen: (choice: PaperChoice) => void
  pending: boolean
  error: string | null
  onRetry?: () => void
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="bottom" className="mx-auto grid gap-3 rounded-t-sheet px-4 pb-[calc(28px+env(safe-area-inset-bottom))] pt-2.5 sm:max-w-[520px]">
        <SheetTitle className="sr-only">Choose your paper</SheetTitle>
        <SheetDescription className="sr-only">Choose the subject, paper, variant and session.</SheetDescription>
        <ChangePaperForm subjects={subjects} initial={initial} onChosen={onChosen} pending={pending} error={error} onRetry={onRetry} />
      </SheetContent>
    </Sheet>
  )
}
