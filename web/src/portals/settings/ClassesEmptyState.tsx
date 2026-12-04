/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { Button } from "@/components/ui/button"

export function ClassesEmptyState({ onCreate }: { onCreate?: () => void }) {
  return (
    <div className="grid justify-items-start gap-4 rounded-card bg-surface-container-lowest p-5 shadow-[inset_0_0_0_1px_var(--color-outline-variant)] sm:p-6">
      <div>
        <p className="font-display text-2xl font-extrabold leading-tight tracking-[-0.02em] text-primary">
          Your first class starts here
        </p>
        <p className="mt-2 max-w-[46ch] text-body-sm text-on-surface-variant">
          Create a class to invite students and see their progress in one place.
        </p>
      </div>
      {onCreate ? <Button variant="primary" onClick={onCreate}>Create a class</Button> : null}
    </div>
  )
}
