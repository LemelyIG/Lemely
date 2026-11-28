import { useState } from "react"
import { Input } from "@/components/ui/input"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import type { PaperChoice } from "@/lib/markingTypes"
import { InlineAlert } from "./InlineAlert"
import { ThemedSelect } from "./ThemedSelect"
import { btnPrimary } from "./styles"

const MONTHS: PaperChoice["sessionMonth"][] = ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]

export interface SubjectOption { code: string; name: string; papers: { number: number }[] }

/** The form body, apart from the sheet so it renders (and tests) without a portal. */
export function ChangePaperForm({ subjects, initial, onChosen, pending, error }: {
  subjects: SubjectOption[]
  initial: PaperChoice | null
  onChosen: (choice: PaperChoice) => void
  pending: boolean
  error: string | null
}) {
  const [choice, setChoice] = useState<PaperChoice>(
    initial ?? { subjectCode: subjects[0]?.code ?? "", paperNumber: subjects[0]?.papers[0]?.number ?? 1, variant: 1, sessionMonth: "May/June", sessionYear: new Date().getFullYear() },
  )
  const subject = subjects.find((s) => s.code === choice.subjectCode)
  return (
    <>
      {subjects.length === 0 ? (
        <InlineAlert>We couldn’t load the subject list. Check your connection and try again.</InlineAlert>
      ) : (
        <>
          <ThemedSelect label="Subject" value={choice.subjectCode} options={subjects.map((s) => ({ value: s.code, label: `${s.name} · ${s.code}` }))} onChange={(code) => {
            const next = subjects.find((s) => s.code === code)
            setChoice({ ...choice, subjectCode: code, paperNumber: next?.papers[0]?.number ?? 1 })
          }} />
          <div className="grid grid-cols-2 gap-3">
            <ThemedSelect label="Paper" value={String(choice.paperNumber)} options={(subject?.papers ?? []).map((p) => ({ value: String(p.number), label: `Paper ${p.number}` }))} onChange={(v) => setChoice({ ...choice, paperNumber: Number(v) })} />
            <ThemedSelect label="Variant" value={String(choice.variant)} options={[1, 2, 3].map((v) => ({ value: String(v), label: `Variant ${v}` }))} onChange={(v) => setChoice({ ...choice, variant: Number(v) })} />
            <ThemedSelect label="Session" value={choice.sessionMonth} options={MONTHS.map((m) => ({ value: m, label: m }))} onChange={(v) => setChoice({ ...choice, sessionMonth: v as PaperChoice["sessionMonth"] })} />
            <Input label="Year" inputMode="numeric" className="font-mono" value={choice.sessionYear ?? ""} onChange={(e) => {
              const digits = e.target.value.replace(/\D/g, "").slice(0, 4)
              setChoice({ ...choice, sessionYear: digits ? Number(digits) : null })
            }} />
          </div>
        </>
      )}
      {error ? <InlineAlert>{error}</InlineAlert> : null}
      <button type="button" className={btnPrimary} disabled={pending || !choice.subjectCode} onClick={() => onChosen(choice)}>Use this paper</button>
    </>
  )
}

/** "No, change it": pick the right paper when detection got it wrong. */
export function ChangePaperSheet({ open, onOpenChange, subjects, initial, onChosen, pending, error }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  subjects: SubjectOption[]
  initial: PaperChoice | null
  onChosen: (choice: PaperChoice) => void
  pending: boolean
  error: string | null
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="bottom" className="mx-auto grid gap-3 rounded-t-sheet px-4 pb-[calc(28px+env(safe-area-inset-bottom))] pt-2.5 sm:max-w-[520px]">
        <SheetTitle className="text-xl font-extrabold">Which paper did you sit?</SheetTitle>
        <SheetDescription className="sr-only">Choose the subject, paper, variant and session.</SheetDescription>
        <ChangePaperForm subjects={subjects} initial={initial} onChosen={onChosen} pending={pending} error={error} />
      </SheetContent>
    </Sheet>
  )
}
