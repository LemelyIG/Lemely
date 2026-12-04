/* Hallmark · pre-emit critique: P5 H4 E4 S5 R3 V4 */
/* Non-modal: role=status over the dimmed question, as in the mock. No scrim, and focus stays in the page. */
import { useEffect, useRef } from "react"
import { Check, Fire } from "@phosphor-icons/react"
import { cn } from "@/lib/utils"
import { Binny } from "@/components/redesign"
import type { RevealView } from "./practiceRunModel"

const SHEET_BG: Record<RevealView["kind"], string> = {
  ok: "bg-success-container",
  part: "bg-[color-mix(in_oklch,var(--grade-c)_10%,var(--md-surface-container-lowest))]",
  zero: "bg-surface-container-lowest",
  wait: "bg-surface-container-lowest",
  failed: "bg-surface-container-lowest",
  limit: "bg-surface-container-lowest",
}

const primaryBtn = "min-h-[50px] w-full rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary shadow-[0_14px_24px_-16px_oklch(0.3_0.07_242/0.7)]"
const quietBtn = "min-h-11 justify-self-center px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant"

export function RevealSheet({
  view,
  isLast,
  onNext,
  onRetry,
  onChallenge,
}: {
  view: RevealView
  isLast: boolean
  onNext: () => void
  onRetry: () => void
  onChallenge: () => void
}) {
  const nextRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (view.kind !== "wait") nextRef.current?.focus({ preventScroll: true })
  }, [view.kind])

  const combo = view.comboLine ? view.comboLine.split(" ")[0] : null

  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "pr-rvl absolute inset-x-0 bottom-0 z-dropdown grid max-h-[min(100%,calc(100dvh-4rem))] gap-3.5 overflow-y-auto overscroll-contain rounded-t-[28px] px-5 pb-[26px] pt-[22px] shadow-[0_-12px_30px_-12px_oklch(0.3_0.05_240/0.25)]",
        SHEET_BG[view.kind],
      )}
    >
      {view.kind === "wait" ? (
        <>
          <div className="flex items-center gap-3">
            <Binny mood="thinking" size={64} motion="idle" aria-hidden />
            <p className="m-0 font-sans text-[15px] font-medium leading-[1.4] text-on-surface">
              <b>{view.title}</b>
              <br />
              <span className="text-[14px] text-on-surface-variant">{view.sub}</span>
            </p>
          </div>
          <div className="flex justify-center gap-1.5" aria-hidden>
            {[0, 1, 2].map((i) => (
              <i key={i} className="pr-dot size-2 rounded-full bg-inverse-primary" />
            ))}
          </div>
        </>
      ) : (
        <>
          <div className="flex items-center gap-3">
            {view.kind === "ok" ? (
              <span className="pr-rvi grid size-11 place-items-center rounded-full bg-success-text text-on-primary">
                <Check size={22} weight="bold" aria-hidden />
              </span>
            ) : view.badge ? (
              <span className="pr-rvi grid size-11 place-items-center rounded-full bg-[color-mix(in_oklch,var(--grade-c)_70%,black)] font-mono text-[14px] font-extrabold text-on-primary">
                {view.badge}
              </span>
            ) : null}
            <b className="flex-1 font-sans text-[22px] font-extrabold text-on-surface">{view.title}</b>
            {view.marks ? (
              <span className={cn("font-mono text-[18px] font-extrabold", view.kind === "ok" ? "text-success-text" : "text-on-surface")}>{view.marks}</span>
            ) : null}
          </div>
          {view.sub ? <p className="m-0 font-sans text-[14px] leading-[1.4] text-on-surface-variant">{view.sub}</p> : null}
          {view.comboLine && view.mood ? (
            <div className="flex items-center gap-3">
              <Binny mood={view.mood} size={56} motion="pop" aria-hidden />
              <p className="m-0 font-sans text-[15px] font-medium text-on-surface">
                <b>{view.comboLine}</b> <Fire size={16} weight="fill" aria-hidden className="inline align-[-2px] text-on-tertiary-container" /> Combo ×{combo}
              </p>
            </div>
          ) : null}
          {view.points.length > 0 ? (
            <ul className="m-0 grid list-none gap-2 p-0 font-sans text-[15px] font-medium text-on-surface">
              {view.points.map((pt) => (
                <li key={pt.text} className="flex items-center gap-2.5">
                  {pt.verdict === "awarded" ? (
                    <Check size={16} weight="bold" aria-label="Met" className="flex-none text-success-text" />
                  ) : (
                    <span aria-label="Missed" role="img" className="size-4 flex-none rounded-full shadow-[inset_0_0_0_2px_var(--md-error)]" />
                  )}
                  {pt.note ?? pt.text}
                </li>
              ))}
            </ul>
          ) : null}
          {view.answerLine ? <p className="m-0 font-sans text-[15px] font-semibold text-on-surface">{view.answerLine}</p> : null}
          {view.reviewLine ? <p className="m-0 font-sans text-[12.5px] font-medium text-on-surface-variant">{view.reviewLine}</p> : null}
          {view.kind === "failed" ? (
            <div className="grid gap-1">
              <button ref={nextRef} type="button" onClick={onRetry} className={primaryBtn}>Try again</button>
              <button type="button" onClick={onNext} className={quietBtn}>Check it later</button>
            </div>
          ) : (
            <button ref={nextRef} type="button" onClick={onNext} className={primaryBtn}>
              {isLast ? "See my result" : "Next question"}
            </button>
          )}
          {view.showChallenge ? (
            <button type="button" onClick={onChallenge} className={quietBtn}>Think this is wrong?</button>
          ) : null}
        </>
      )}
    </div>
  )
}
