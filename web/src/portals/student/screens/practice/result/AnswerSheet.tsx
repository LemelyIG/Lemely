// web/src/portals/student/screens/practice/result/AnswerSheet.tsx
/* A tapped answer row ("Practice answer: Qn" in the mock). It shows the prompt,
   what the student wrote, and the stored check's points, from GET .../run. */
import { Check } from "@phosphor-icons/react"
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet"
import { usePracticeRun } from "@/lib/hooks/usePracticeRunApi"

export function AnswerSheet({ assignmentId, questionRef, onClose }: { assignmentId: string; questionRef: string | null; onClose: () => void }) {
  const run = usePracticeRun(questionRef ? assignmentId : "")
  const q = run.data?.questions.find((x) => x.questionRef === questionRef)
  return (
    <Sheet open={questionRef !== null} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="bottom" className="grid max-h-[85dvh] gap-3 overflow-auto rounded-t-[28px] px-5 pb-[26px] pt-[22px]">
        <SheetTitle className="m-0 font-sans text-[18px] font-extrabold text-on-surface">Question {q?.position ?? ""}</SheetTitle>
        {q ? (
          <>
            <p className="m-0 whitespace-pre-line font-sans text-[16px] font-semibold leading-[1.5] text-on-surface">{q.prompt}</p>
            {q.workingText ? <pre className="m-0 whitespace-pre-wrap font-mono text-[14px] text-on-surface-variant">{q.workingText}</pre> : null}
            <p className="m-0 font-mono text-[15px] text-on-surface">{q.answerText ?? "No answer"}</p>
            {q.check?.points.length ? (
              <ul className="m-0 grid list-none gap-2 p-0 font-sans text-[15px] text-on-surface">
                {q.check.points.map((pt) => (
                  <li key={pt.text} className="flex items-center gap-2.5">
                    {pt.verdict === "awarded" ? <Check size={16} weight="bold" aria-label="Met" className="text-success-text" /> : <span aria-label="Missed" className="size-4 rounded-full shadow-[inset_0_0_0_2px_var(--md-error)]" />}
                    {pt.note ?? pt.text}
                  </li>
                ))}
              </ul>
            ) : null}
          </>
        ) : (
          <p className="m-0 font-sans text-[14px] text-on-surface-variant">Loading…</p>
        )}
      </SheetContent>
    </Sheet>
  )
}
