/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useState } from "react"
import { Keyboard, Printer, X } from "@phosphor-icons/react"
import { cn } from "@/lib/utils"
import { Binny } from "@/components/redesign"
import { PageHeading } from "@/components/ui/page-heading"
import type { PracticeRun } from "@/lib/practiceRunTypes"
import { startView } from "./practiceRunModel"
import { navigateRadioGroup } from "./radioNavigation"
import { useFitViewport } from "./useFitViewport"
import "./practiceRun.css"

type Mode = "here" | "print"

/** Hover and press for the raw buttons here, the same recipe `Button` uses: colour shift, 0.98 press, `--dur-fast`. */
const PRESS =
  "transition-[color,background-color,transform] duration-[var(--dur-fast)] ease-out-soft active:scale-[0.98] lm-press lm-press-scale motion-reduce:transition-none"
/** Each hover colour sits in the same recipe as the transition that animates it, so no button snaps between states. */
const TONE_BUTTON = `hover:bg-primary-container/70 ${PRESS}`
const PRIMARY_BUTTON = `hover:bg-primary-hover ${PRESS}`

export function PracticeStart({
  run,
  subjectName,
  onStart,
  onPrint,
  onClose,
}: {
  run: PracticeRun
  subjectName: string
  onStart: () => void
  onPrint: () => void
  onClose: () => void
}) {
  const [mode, setMode] = useState<Mode>("here")
  const view = startView(run, subjectName)
  const fit = useFitViewport<HTMLDivElement>()
  const card = (m: Mode) =>
    cn(
      "grid justify-items-start gap-1 rounded-[18px] bg-surface-container-lowest px-3 py-3.5 text-start text-on-surface",
      "focus-visible:outline-[2.5px] focus-visible:outline-offset-[3px] focus-visible:outline-primary",
      mode === m ? "bg-primary-container shadow-[inset_0_0_0_2.5px_var(--md-primary)]" : "shadow-[inset_0_0_0_1.5px_var(--md-outline)]",
    )

  return (
    <div ref={fit} className="relative isolate mx-auto flex min-h-[calc(100dvh-4rem)] w-full max-w-[640px] flex-col gap-3 px-5 pb-[26px] pt-4 before:pointer-events-none before:absolute before:inset-0 before:-z-10 before:bg-[radial-gradient(ellipse_46%_58%_at_50%_22%,color-mix(in_oklch,var(--md-primary-container)_60%,transparent),transparent)] before:[mask-image:linear-gradient(180deg,transparent,#000_26%)] before:content-['']">
      <button type="button" aria-label="Close" onClick={onClose} className={cn("grid size-11 place-items-center rounded-[14px] bg-primary-container text-primary", TONE_BUTTON)}>
        <X size={20} aria-hidden />
      </button>
      <div className="self-center">
        <Binny mood="happy" size={112} motion="idle" aria-hidden />
      </div>
      <PageHeading repeatsTitle={false} className="m-0 text-center font-display text-[34px] font-extrabold leading-[1.05] tracking-[-0.03em] text-primary">{view.title}</PageHeading>
      <p className="m-0 text-center font-sans text-[14px] font-medium text-on-surface-variant">{view.sub}</p>
      {view.goal ? (
        <div className="flex items-center gap-3.5 px-1 py-3">
          <span className="min-w-16 text-center font-mono text-[30px] font-extrabold leading-none text-success-text">{view.goal.value}</span>
          <span className="grid">
            <b className="font-sans text-[15px] font-bold text-on-surface">{view.goal.title}</b>
            <span className="text-[13px] text-on-surface-variant">{view.goal.sub}</span>
          </span>
        </div>
      ) : null}
      {view.covers.length > 0 ? (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-1 font-sans text-[13px] font-semibold text-on-surface-variant">Covers</span>
          {view.covers.map((c) => (
            <span key={c} className="rounded-[10px] bg-primary-container px-2.5 py-[5px] font-sans text-[13px] font-semibold text-primary">{c}</span>
          ))}
        </div>
      ) : null}
      <div role="radiogroup" aria-label="How do you want to answer?" onKeyDown={navigateRadioGroup} className="mt-auto grid grid-cols-2 gap-2.5">
        <button type="button" role="radio" aria-checked={mode === "here"} tabIndex={mode === "here" ? 0 : -1} onClick={() => setMode("here")} className={card("here")}>
          <Keyboard size={20} aria-hidden className="mb-1 text-primary" />
          <b className="font-sans text-[15px] font-bold">Answer here</b>
          <span className="font-sans text-[12.5px] leading-[1.35] text-on-surface-variant">Type or tap. Marked when you finish.</span>
        </button>
        <button type="button" role="radio" aria-checked={mode === "print"} tabIndex={mode === "print" ? 0 : -1} onClick={() => setMode("print")} className={card("print")}>
          <Printer size={20} aria-hidden className="mb-1 text-primary" />
          <b className="font-sans text-[15px] font-bold">Print and scan</b>
          <span className="font-sans text-[12.5px] leading-[1.35] text-on-surface-variant">Solve on paper, away from the screen.</span>
        </button>
      </div>
      {mode === "here" ? (
        <button type="button" onClick={onStart} className={cn("min-h-[50px] w-full rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary shadow-[0_14px_24px_-16px_oklch(0.3_0.07_242/0.7)]", PRIMARY_BUTTON)}>
          Start
        </button>
      ) : (
        <button type="button" onClick={onPrint} className={cn("inline-flex min-h-[50px] w-full items-center justify-center gap-2 rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary", PRIMARY_BUTTON)}>
          <Printer size={20} aria-hidden /> Print the questions
        </button>
      )}
      {/* "I've done it, scan" is held back until a practice-scan marking path exists (ruling: print only). */}
    </div>
  )
}
