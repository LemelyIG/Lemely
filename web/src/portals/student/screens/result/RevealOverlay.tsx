/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
// web/src/portals/student/screens/result/RevealOverlay.tsx
import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { createPortal } from "react-dom"
import { Button } from "@/components/ui/button"
import { prefersReducedMotion } from "@/lib/celebration"
import { lockScroll } from "@/lib/scrollLock"
import type { PaperResult } from "@/lib/paperResultTypes"
import { HoldButton } from "./HoldButton"
import { RevealFlight } from "./RevealFlight"
import { binnyMoodFor, gradeColour, gradeTier, heroLine, paperMeta, subjectTitle } from "./resultModel"
import {
  COUNT_MS, TIMINGS, countValue, heartbeatSeconds, holdHint, scrambleIntervalMs, shouldShake, suspenseOpacity,
} from "./revealChoreography"

type Phase = "hold" | "celebrate" | "ready" | "out"

/* Mock .ov: the suspense hold (no Binny on it), then the celebration where Binny reacts. No confetti. */
export function RevealOverlay({ result, onDocked }: { result: PaperResult; onDocked: () => void }) {
  const reduced = prefersReducedMotion()
  const [phase, setPhase] = useState<Phase>("hold")
  const [p, setP] = useState(0)
  const [digits, setDigits] = useState(["?", "?"])
  const [score, setScore] = useState(0)
  const [flash, setFlash] = useState(false)
  const [stackBottom, setStackBottom] = useState(440)
  const goRef = useRef<HTMLButtonElement>(null)
  const holdBtn = useRef<HTMLButtonElement>(null)
  const lastScramble = useRef(0)
  const tier = gradeTier(result.grade)

  // Lock page scroll under the overlay; focus the hold button for keyboard users.
  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const unlock = lockScroll()
    holdBtn.current?.focus()
    return () => {
      unlock()
      if (previousFocus?.isConnected) previousFocus.focus()
    }
  }, [])

  // Digit scramble follows tension.
  useEffect(() => {
    if (phase !== "hold" || reduced || p <= 0.02) {
      setDigits(["?", "?"])
      return
    }
    const now = performance.now()
    if (now - lastScramble.current > scrambleIntervalMs(p)) {
      lastScramble.current = now
      setDigits([String(Math.floor(Math.random() * 10)), String(Math.floor(Math.random() * 10))])
    }
  }, [p, phase, reduced])

  // Count-up on reveal.
  useEffect(() => {
    if (phase !== "celebrate") return
    if (reduced) {
      setScore(result.awardedMarks)
      return
    }
    const t0 = performance.now()
    let raf = 0
    const step = () => {
      const t = (performance.now() - t0) / COUNT_MS
      setScore(countValue(result.awardedMarks, t))
      if (t < 1) raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [phase, reduced, result.awardedMarks])

  // Measure where the result stack ends: Binny's free zone starts below it.
  useLayoutEffect(() => {
    if (phase === "hold") return
    const rect = goRef.current?.getBoundingClientRect?.()
    if (rect) setStackBottom(rect.bottom)
  }, [phase])

  const opacity = suspenseOpacity(p)
  const overlay = (
    <div
      className="s1-ov"
      data-phase={phase}
      data-tier={tier}
      data-shake={phase === "hold" && shouldShake(p, reduced)}
      data-flash={flash}
      style={{ ["--cb" as string]: `${stackBottom}px` }}
      role="dialog"
      aria-modal="true"
      aria-label={`Your ${subjectTitle(result)} result`}
      onKeyDown={(event) => {
        if (event.key !== "Tab") return
        event.preventDefault()
        if (phase === "hold") holdBtn.current?.focus()
        else if (phase === "ready") goRef.current?.focus()
      }}
    >
      <div className="s1-ovbg" />
      <div className="s1-stage">
        <div className="s1-holdui">
          <div className="s1-subj">
            <h2>Your {subjectTitle(result)} result is in</h2>
            <span className="s1-paper-meta" dir="ltr">{paperMeta(result)}</span>
          </div>
          <div className="s1-midb" aria-hidden>
            <div className="s1-susp" dir="ltr">
              <span style={{ opacity: opacity.digits }}>{digits[0]}</span>
              <span style={{ opacity: opacity.digits }}>{digits[1]}</span>
              <small>/{result.maxMarks}</small>
            </div>
            <div className="s1-gq">
              <span className="text-label-sm uppercase text-inverse-on-surface/70">Grade</span>
              <b style={{ opacity: opacity.grade }}>?</b>
            </div>
          </div>
          <div className="s1-bot">
            <HoldButton
              buttonRef={holdBtn}
              active={phase === "hold"}
              heartbeat={heartbeatSeconds(p)}
              onProgress={setP}
              onComplete={() => {
                setFlash(!reduced)
                setPhase("celebrate")
              }}
            />
            <p className="s1-hint" aria-live="polite">{holdHint(p)}</p>
          </div>
        </div>
      </div>
      <div className="s1-pz" aria-hidden>
        <div className="s1-pulse" />
        <div className="s1-pulse" />
        <div className="s1-pulse" />
      </div>
      <div className="s1-res">
        <p className="s1-res-score" dir="ltr" aria-live="polite">
          {score}
          <small>/{result.maxMarks}</small>
        </p>
        {result.grade ? (
          <p className="s1-res-grade" style={{ background: gradeColour(result.grade) }}>{result.grade}</p>
        ) : null}
        <p className="s1-res-line">{heroLine(result)}</p>
        <Button ref={goRef} variant="primary" size="lg" className="s1-res-go" onClick={() => setPhase("out")} tabIndex={phase === "ready" ? 0 : -1}>
          See my result
        </Button>
      </div>
      <RevealFlight
        tier={tier}
        mood={binnyMoodFor(result.grade)}
        stackBottom={stackBottom}
        active={phase !== "hold"}
        leaving={phase === "out"}
        reduced={reduced}
        onSettled={() => {
          setPhase((cur) => (cur === "celebrate" ? "ready" : cur))
          requestAnimationFrame(() => goRef.current?.focus())
        }}
        onGone={() => {
          setTimeout(onDocked, reduced ? 0 : TIMINGS.overlayOut)
        }}
      />
    </div>
  )
  return createPortal(overlay, document.body)
}
