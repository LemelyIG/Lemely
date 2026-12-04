/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { GhostRows } from "@/components/redesign"
import { nothingToRank } from "../model/topicsModel"

export function TopicsFirstRun({ childName }: { childName: string }) {
  const copy = nothingToRank(childName)
  return (
    <div className="grid gap-4">
      <div className="flex flex-col items-center gap-3 px-2 pt-5 text-center">
        <h2 className="mt-1.5 font-display text-3xl leading-[1.15] font-extrabold tracking-[-0.02em] text-balance text-primary">
          {copy.heading}
        </h2>
        <p className="max-w-[30ch] text-md leading-[1.4] font-medium text-on-surface-variant">{copy.body}</p>
      </div>
      <div aria-hidden="true" className="opacity-50">
        <GhostRows rows={3} withLeading />
      </div>
    </div>
  )
}

export function TopicsNothingWeak() {
  return (
    <p className="py-3 text-md leading-[1.4] font-medium text-on-surface-variant">
      Nothing stands out yet. Weak topics appear here once a few papers have been marked.
    </p>
  )
}
