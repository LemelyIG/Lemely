/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { StudentOption } from "@/lib/markingTypes"
import type { LinkAction, LinkActionKind, LinkLine } from "@/lib/marking/viewModel"
import { StudentPicker } from "./StudentPicker"
import { btnOutline, btnPrimary, btnTonal } from "./styles"

/** What the picker needs to save a choice for this paper. */
export interface LinkChooser {
  paperId: string
  /** The student the paper is linked to now, so the picker marks them. */
  selectedId?: string | null
  onChoose: (option: StudentOption | null) => void
}

const TONE: Record<LinkLine["tone"], string> = {
  quiet: "text-on-surface-variant",
  ok: "text-on-surface",
  attention: "text-on-surface",
  problem: "text-on-error-container",
}

const PANEL: Record<LinkLine["tone"], string> = {
  quiet: "",
  ok: "",
  attention: "",
  problem: "rounded-inner bg-error-container px-3 py-2",
}

const LINK_BUTTON = "min-h-11 px-1 text-sm font-bold text-primary underline-offset-2 hover:underline"

function buttonClass(action: LinkAction, tone: LinkLine["tone"]): string {
  if (action.kind === "change") return LINK_BUTTON
  const base = action.primary ? btnPrimary : tone === "problem" ? btnOutline : btnTonal
  return `${base} min-h-11 px-3.5 py-2`
}

/**
 * A paper's student line: "Marked as Amira Hassan · change", or what the teacher has to do. A "change" or
 * "Choose student" action opens the student picker for this paper; the rest call `onAction`.
 */
export function LinkLineView({ line, onAction, chooser, className = "" }: {
  line: LinkLine
  onAction: (kind: LinkActionKind) => void
  chooser?: LinkChooser
  className?: string
}) {
  const hasChange = line.actions.some((a) => a.kind === "change")
  return (
    <div
      className={`grid gap-1 ${PANEL[line.tone]} ${className}`}
      role={line.tone === "problem" ? "alert" : undefined}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className={`min-w-0 text-sm font-semibold text-pretty ${TONE[line.tone]}`}>{line.text}</span>
        {hasChange ? <span aria-hidden className="text-on-surface-variant">·</span> : null}
        {line.actions.map((action) => {
          const cls = buttonClass(action, line.tone)
          const opensPicker = action.kind === "change" || action.kind === "choose"
          if (opensPicker && chooser) {
            return (
              <StudentPicker
                key={action.kind}
                paperId={chooser.paperId}
                selectedId={chooser.selectedId}
                onChoose={chooser.onChoose}
                trigger={(props) => <button type="button" className={cls} {...props}>{action.label}</button>}
              />
            )
          }
          return (
            <button key={action.kind} type="button" className={cls} onClick={() => onAction(action.kind)}>
              {action.label}
            </button>
          )
        })}
      </div>
      {line.hint ? <p className="text-dense-sm text-on-surface-variant">{line.hint}</p> : null}
    </div>
  )
}
