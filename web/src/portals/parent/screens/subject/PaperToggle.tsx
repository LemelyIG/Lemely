/* Hallmark · pre-emit critique: P3 H4 E3 S4 R4 V3 */
export function PaperToggle({
  tabs,
  value,
  onChange,
}: {
  tabs: { paperNumber: number; label: string }[]
  value: number
  onChange: (paperNumber: number) => void
}) {
  if (tabs.length < 2) return null
  return (
    <div role="tablist" aria-label="Choose a paper" className="inline-flex gap-0.5 rounded-xl bg-surface-container-high p-[3px]">
      {tabs.map((tab) => {
        const selected = tab.paperNumber === value
        return (
          <button
            key={tab.paperNumber}
            type="button"
            role="tab"
            aria-selected={selected}
            onClick={() => onChange(tab.paperNumber)}
            className={
              "relative min-h-11 cursor-pointer rounded-row border-0 px-3 text-dense font-semibold before:absolute before:inset-x-0 before:-inset-y-1 before:content-[''] focus-visible:outline-[2.5px] focus-visible:outline-offset-2 focus-visible:outline-primary " +
              (selected
                ? "bg-surface-container-lowest text-primary shadow-panel"
                : "bg-transparent text-on-surface-variant")
            }
          >
            {tab.label}
          </button>
        )
      })}
    </div>
  )
}
