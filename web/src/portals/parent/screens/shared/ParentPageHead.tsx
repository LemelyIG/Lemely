import type { ReactNode } from "react"

/** The mock's `.sjhd` / desktop `.dtop` head: title, quiet sub line, optional trailing control. */
export function ParentPageHead({ title, sub, trailing }: { title: string; sub?: string; trailing?: ReactNode }) {
  return (
    <header className="flex items-center gap-2.5 pt-3.5 pb-1.5 xl:gap-5 xl:pt-6 xl:pb-2">
      <div className="grid min-w-0 flex-1">
        <h1 className="font-display text-[28px] leading-[1.1] font-extrabold tracking-[-0.03em] text-primary">{title}</h1>
        {sub ? <span className="text-[13px] font-medium text-on-surface-variant">{sub}</span> : null}
      </div>
      {trailing}
    </header>
  )
}
