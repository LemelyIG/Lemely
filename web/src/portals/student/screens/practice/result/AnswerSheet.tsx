/* Hallmark · pre-emit critique: P3 H3 E3 S4 R4 V3 */
// web/src/portals/student/screens/practice/result/AnswerSheet.tsx
/* A tapped answer row ("Practice answer: Qn" in the mock). It shows the prompt,
   what the student wrote, and the stored check's points, from GET .../run. */
import { Check } from "@phosphor-icons/react"
import { QueryState } from "@/components/ui/query-state"
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet"
import { SkeletonLine } from "@/components/ui/skeleton"
import { usePracticeRun } from "@/lib/hooks/usePracticeRunApi"
import { studentLoadFailureMessage } from "@/lib/studentOutcome"
import { keepCachedContent } from "../cachedQuery"

export function AnswerSheet({ assignmentId, questionRef, onClose }: { assignmentId: string; questionRef: string | null; onClose: () => void }) {
  const run = usePracticeRun(questionRef ? assignmentId : "")
  const q = run.data?.questions.find((x) => x.questionRef === questionRef)
  return (
    <Sheet open={questionRef !== null} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="bottom" className="grid max-h-[85dvh] gap-3 overflow-auto rounded-t-[28px] px-5 pb-[26px] pt-[22px]">
        <SheetTitle className="m-0 font-sans text-[18px] font-extrabold text-on-surface">Question {q?.position ?? ""}</SheetTitle>
        <QueryState
          query={keepCachedContent(run)}
          skeleton={
            <div role="status" aria-label="Loading" className="grid gap-3">
              <SkeletonLine announce={false} className="h-4" width="100%" />
              <SkeletonLine announce={false} className="h-4" width="85%" />
              <SkeletonLine announce={false} className="h-4" width="40%" />
            </div>
          }
          error={{ heading: "Couldn't load this answer", body: studentLoadFailureMessage, compact: true }}
        >
          {(data) => {
            const item = data.questions.find((x) => x.questionRef === questionRef)
            if (!item) return <p className="m-0 font-sans text-[14px] text-on-surface-variant">This question isn't in the set any more.</p>
            return (
              <>
                <p className="m-0 whitespace-pre-line font-sans text-[16px] font-semibold leading-[1.5] text-on-surface">{item.prompt}</p>
                {item.workingText ? <pre className="m-0 whitespace-pre-wrap font-mono text-[14px] text-on-surface-variant">{item.workingText}</pre> : null}
                <p className="m-0 font-mono text-[15px] text-on-surface">{item.answerText ?? "No answer"}</p>
                {item.check?.points.length ? (
                  <ul className="m-0 grid list-none gap-2 p-0 font-sans text-[15px] text-on-surface">
                    {item.check.points.map((pt) => (
                      <li key={pt.text} className="flex items-center gap-2.5">
                        {pt.verdict === "awarded" ? <Check size={16} weight="bold" aria-label="Met" className="text-success-text" /> : <span aria-label="Missed" className="size-4 rounded-full shadow-[inset_0_0_0_2px_var(--md-error)]" />}
                        {pt.note ?? pt.text}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </>
            )
          }}
        </QueryState>
      </SheetContent>
    </Sheet>
  )
}
