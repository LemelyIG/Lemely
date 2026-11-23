/* Hallmark · pre-emit critique: P3 H4 E3 S4 R4 V3 */
import type { FilterChip } from "../model/topicsModel"
import { SubjectDot } from "../shared/SubjectDot"

export function SubjectFilter({
  chips,
  value,
  onChange,
}: {
  chips: FilterChip[]
  value: string
  onChange: (code: string) => void
}) {
  if (chips.length === 0) return null
  return (
    <div role="tablist" aria-label="Subject" className="-mx-[18px] flex flex-none gap-1.5 overflow-x-auto px-[18px] [scrollbar-width:none] xl:mx-0 xl:px-0">
      {chips.map((chip) => {
        const selected = chip.code === value
        return (
          <button
            key={chip.code}
            type="button"
            role="tab"
            aria-selected={selected}
            onClick={() => onChange(chip.code)}
            className={
              "relative inline-flex min-h-10 flex-none cursor-pointer items-center gap-1.5 rounded-xl border-0 px-3.5 text-dense-lg font-semibold before:absolute before:inset-x-0 before:-inset-y-0.5 before:content-[''] focus-visible:outline-[2.5px] focus-visible:outline-offset-2 focus-visible:outline-primary " +
              (selected
                ? "bg-primary text-on-primary"
                : "bg-surface-container-lowest text-on-surface shadow-[inset_0_0_0_1.5px_var(--color-outline-variant)]")
            }
          >
            {chip.tone ? <SubjectDot tone={chip.tone} /> : null}
            {chip.label}
          </button>
        )
      })}
    </div>
  )
}
