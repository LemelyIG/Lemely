/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { GhostRows, H2Row, StepsPath, Walkthrough } from "@/components/redesign"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { firstRunBasis, firstRunSteps } from "../model/subjectModel"

export function SubjectLoading({ label }: { label: string }) {
  return (
    <div className="grid gap-3.5" aria-busy="true" aria-label={`Loading ${label}`}>
      <SkeletonBlock announce={false} className="h-[22px] w-[150px]" />
      <div className="grid h-[108px] grid-cols-5 items-end gap-2">
        {[38, 50, 56, 84, 100].map((h) => (
          <SkeletonBlock key={h} announce={false} className="rounded-[14px_14px_4px_4px]" style={{ height: `${h}%` }} />
        ))}
      </div>
      <SkeletonBlock announce={false} className="h-[54px] rounded-inner" />
      <GhostRows rows={3} />
    </div>
  )
}

export function SubjectFirstRun({ childName, subjectName }: { childName: string; subjectName: string }) {
  return (
    <div className="grid gap-6">
      <p className="m-0 flex flex-wrap gap-x-4 text-sm font-medium text-on-surface-variant">
        <span>
          Predicted <b className="ms-1 font-display text-lg font-extrabold">–</b>
        </span>
        <span>
          <span aria-hidden="true" className="me-4 text-outline">
            ·
          </span>
          No papers yet
        </span>
      </p>
      <section className="grid gap-2.5" aria-label="Marks per paper">
        <H2Row title="Marks per paper" />
        <StepsPath papers={[]} goal="A*" ghosts={4} aria-label="No papers marked yet" />
        <p className="m-0 mt-1 text-dense-lg leading-[1.4] font-medium text-on-surface-variant">{firstRunBasis(subjectName, childName)}</p>
      </section>
      <Walkthrough steps={firstRunSteps(subjectName, childName)} />
    </div>
  )
}
