/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V3 */
import type { ReactNode } from "react"
import { PageHeading } from "@/components/ui/page-heading"
import { ChildSwitcher } from "@/portals/parent/ChildSwitcher"

/** The mock's `.sjhd` / desktop `.dtop` head: title, quiet sub line, the child switcher (child routes only), then an optional trailing control. */
export function ParentPageHead({
  title,
  sub,
  trailing,
  repeatsTitle,
}: {
  title: string
  sub?: string
  trailing?: ReactNode
  /** True when the shell bar shows this same title (hidden visually on native, kept as the one h1). */
  repeatsTitle: boolean
}) {
  return (
    <header className="flex items-center gap-2.5 pt-3.5 pb-1.5 xl:gap-5 xl:pt-6 xl:pb-2">
      <div className="grid min-w-0 flex-1">
        <PageHeading repeatsTitle={repeatsTitle} className="font-display text-3xl text-balance leading-[1.1] font-extrabold tracking-[-0.03em] text-primary">
          {title}
        </PageHeading>
        {sub ? <span className="text-dense font-medium text-on-surface-variant">{sub}</span> : null}
      </div>
      <ChildSwitcher className="shrink-0" />
      {trailing}
    </header>
  )
}
