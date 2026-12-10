/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Check, FileText, X } from "@phosphor-icons/react"
import { StudentPicker } from "@/components/scan/StudentPicker"
import type { LinkChooser } from "@/components/scan/LinkLine"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"
import { linkLine, type LinkActionKind, type LinkProblem } from "@/lib/marking/viewModel"
import { cn } from "@/lib/utils"
import { toPaperLink } from "./ledgerLink"
import {
  chipOf,
  paperCode,
  personLine,
  stepStates,
  trackText,
  type ChipTone,
  type LedgerPaper,
  type StepState,
} from "./markPapersViewModel"

/*
 * Type in this screen uses the theme's size utilities (`text-dense-sm`, `text-md`, ...) with a weight beside them,
 * not the `text-body-*` / `text-label` shorthands: those set `font:` unlayered and would drop the weight.
 */

/** Button sizes on top of `Button`/`buttonVariants`: compact 36px for a card, 44px for the header and the sheet. */
export const BTN_SM = "h-9 gap-1.5 rounded-md px-3 text-dense font-bold"
export const BTN_MD = "min-h-11 gap-[7px] rounded-button px-4 text-sm font-bold"
/** Filled in the container role: the card's Release. Used with `variant="ghost"`. */
export const BTN_TONAL = "bg-primary-container text-on-primary-container hover:bg-primary-container hover:text-on-primary-container hover:brightness-110"
/** Outlined: Open, Try again, Open review queue. Used with `variant="secondary"`. */
export const BTN_OUTLINED = "border-outline bg-transparent hover:bg-surface-container-low"

/** The colour a step of the lifecycle wears everywhere: funnel underline, thumbnail edge, chip dot. */
export const TONE_BAR: Record<ChipTone, string> = {
  neutral: "bg-on-surface-variant",
  review: "bg-tertiary",
  waiting: "bg-primary",
  released: "bg-success",
  failed: "bg-error",
}

const CHIP: Record<ChipTone, string> = {
  neutral: "bg-surface-container-high text-on-surface",
  review: "bg-tertiary-container text-on-tertiary-container",
  waiting: "bg-primary-container text-on-primary-container",
  released: "bg-success-container text-on-success-container",
  failed: "bg-transparent text-error shadow-[inset_0_0_0_1px_var(--color-error)]",
}

export function StatusChip({ paper }: { paper: LedgerPaper }) {
  const chip = chipOf(paper)
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-pill px-2.5 py-[3px] text-xs leading-[1.3] font-bold whitespace-nowrap", CHIP[chip.tone])}>
      <span aria-hidden className="size-[7px] flex-none rounded-full bg-current" />
      {chip.label}
    </span>
  )
}

export function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={cn("inline-block size-3 flex-none rounded-full border-2 border-outline border-t-primary motion-safe:animate-spin", className)}
    />
  )
}

/** Four segments, Read to Graded, with the live line under them. Only a paper still in the works carries it. */
export function Tracker({ paper }: { paper: LedgerPaper }) {
  const states = stepStates(paper)
  const seg: Record<StepState, string> = {
    done: "bg-primary",
    active: "bg-primary/40 motion-safe:animate-pulse",
    failed: "bg-error",
    idle: "bg-surface-container-highest",
  }
  return (
    <div className="grid min-w-0 gap-1.5">
      <div className="grid grid-cols-4 gap-[3px]" role="img" aria-label={`Step ${states.findIndex((s) => s !== "done") + 1} of 4`}>
        {states.map((s, i) => (
          <span key={i} className={cn("h-1.5 rounded-bar", seg[s])} />
        ))}
      </div>
      <div aria-hidden className="grid grid-cols-4 gap-[3px] font-mono text-3xs leading-none font-semibold tracking-[0.03em] text-on-surface-variant uppercase">
        {LEDGER_COPY.steps.map((label, i) => (
          <span key={label} className={states[i] === "done" ? "text-on-surface" : undefined}>
            {label}
          </span>
        ))}
      </div>
      <p className={cn("truncate text-dense-sm font-semibold", paper.lifecycle === "failed" ? "text-on-surface-variant" : "text-on-surface")}>
        {trackText(paper)}
      </p>
    </div>
  )
}

const LINK = "min-h-6 text-dense-sm font-bold text-primary underline-offset-3 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"

/**
 * The student line, quiet: reading shows a spinner, a linked paper says how, anything else is text and a
 * text link. The picker and the link rules are the upload screen's (`linkLine`, `StudentPicker`).
 */
export function LinkNote({
  paper,
  chooser,
  problem,
  onAction,
  maxActions,
  className,
}: {
  paper: LedgerPaper
  chooser: LinkChooser
  problem?: LinkProblem
  onAction: (kind: LinkActionKind) => void
  /** A card offers at most the line's first way out; the sheet offers all of them. */
  maxActions?: number
  className?: string
}) {
  const link = toPaperLink(paper.link)
  if (!link) return null
  const who = personLine(paper)
  if (who.kind === "reading" && !problem) {
    return (
      <p className={cn("flex items-center gap-1.5 text-dense-sm font-medium text-on-surface-variant", className)}>
        <Spinner />
        {LEDGER_COPY.findingName}
      </p>
    )
  }
  const line = linkLine(link, problem)
  if (!line) return null
  const text = who.kind === "named" && !problem ? (paper.link?.state === "confirmed" ? LEDGER_COPY.nameFrom.confirmed : LEDGER_COPY.nameFrom.auto) : line.text
  const failed = line.tone === "problem" || paper.link?.state === "read_failed"
  const tone = failed ? "text-error font-semibold" : line.tone === "attention" ? "text-on-tertiary-container font-bold" : "text-on-surface-variant font-medium"
  const actions = maxActions === undefined ? line.actions : line.actions.slice(0, maxActions)
  return (
    <div className={cn("flex flex-wrap items-center gap-x-2 text-dense-sm", className)}>
      <span className={tone}>{text}</span>
      {actions.map((action, i) => {
        const opens = action.kind === "change" || action.kind === "choose"
        const label = action.kind === "choose" && paper.link?.state !== "weak" ? LEDGER_COPY.linkStudent : action.label
        const link = failed && !opens ? LINK.replace("text-primary", "text-error") : LINK
        return (
          <span key={action.kind} className="inline-flex items-center gap-2">
            {i > 0 || who.kind === "named" ? <span aria-hidden className="text-on-surface-variant opacity-50">·</span> : null}
            {opens ? (
              <StudentPicker
                paperId={chooser.paperId}
                selectedId={chooser.selectedId}
                onChoose={chooser.onChoose}
                trigger={(props) => <button type="button" className={link} {...props}>{label}</button>}
              />
            ) : (
              <button type="button" className={link} onClick={() => onAction(action.kind)}>{label}</button>
            )}
          </span>
        )
      })}
    </div>
  )
}

/** A small page tile: the paper code on a paper ground and a status-coloured top edge; the scan replaces it when it loads. */
export function Thumb({ paper, src }: { paper: LedgerPaper; src: string | null | undefined }) {
  const tone = chipOf(paper).tone
  const code = paperCode(paper)
  return (
    <div aria-hidden className="relative grid h-14 w-11 flex-none place-items-center overflow-hidden rounded-bar bg-surface-container-lowest shadow-[inset_0_0_0_1px_var(--color-outline)]">
      <span className={cn("absolute inset-x-0 top-0 h-[3px]", tone === "neutral" ? "bg-outline" : TONE_BAR[tone])} />
      {src ? (
        <img src={src} alt="" loading="lazy" className="size-full object-cover" />
      ) : code ? (
        <span className="px-0.5 text-center font-mono text-3xs leading-tight font-semibold text-on-surface-variant">{code}</span>
      ) : (
        <FileText size={18} className="text-on-surface-variant" />
      )}
    </div>
  )
}

/** One step's dot in the sheet's step list. */
export function StepDot({ state }: { state: StepState }) {
  const base = "relative grid size-[22px] flex-none place-items-center rounded-full"
  if (state === "done") return <span aria-hidden className={cn(base, "bg-primary text-on-primary")}><Check size={12} weight="bold" /></span>
  if (state === "failed") return <span aria-hidden className={cn(base, "bg-error text-on-error")}><X size={12} weight="bold" /></span>
  if (state === "active") return <span aria-hidden className={cn(base, "bg-primary-container")}><Spinner className="size-2.5 border-[1.5px]" /></span>
  return <span aria-hidden className={cn(base, "bg-surface-container-highest")} />
}
