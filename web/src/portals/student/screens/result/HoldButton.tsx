/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
// web/src/portals/student/screens/result/HoldButton.tsx
import { useEffect, useRef, type RefObject } from "react"
import { holdProgress } from "./revealChoreography"

/**
 * Press and hold for 900ms. Releasing early resets to 0. Enter or Space reveals at
 * once (the mock's keyboard path), and so does a click with no pointer behind it
 * (`detail === 0`: a screen reader or switch "activate"), so the reveal never needs
 * a held pointer. A second pointer-down while the hold runs is ignored.
 * Progress is reported every frame and written to `--hp` for the conic ring.
 */
export function HoldButton({
  onProgress, onComplete, heartbeat, buttonRef, active = true, describedBy,
}: { onProgress: (p: number) => void; onComplete: () => void; heartbeat: string; buttonRef?: RefObject<HTMLButtonElement | null>; active?: boolean; describedBy?: string }) {
  const own = useRef<HTMLButtonElement>(null)
  const ref = buttonRef ?? own
  const raf = useRef(0)
  const done = useRef(false)
  const running = useRef(false)

  useEffect(() => () => cancelAnimationFrame(raf.current), [])

  // Once the overlay has moved on (Escape revealed it, say) this button is finished: no late reveal, no running hold.
  useEffect(() => {
    if (active) return
    done.current = true
    cancelAnimationFrame(raf.current)
  }, [active])

  function set(p: number) {
    ref.current?.style.setProperty("--hp", String(p))
    onProgress(p)
  }

  function start(e: React.PointerEvent) {
    if (!active || done.current || running.current) return
    e.preventDefault()
    running.current = true
    ref.current?.setPointerCapture?.(e.pointerId)
    const t0 = performance.now()
    const step = () => {
      const p = holdProgress(performance.now() - t0)
      set(p)
      if (p >= 1) {
        done.current = true
        onComplete()
        return
      }
      raf.current = requestAnimationFrame(step)
    }
    raf.current = requestAnimationFrame(step)
  }

  function stop() {
    if (done.current) return
    running.current = false
    cancelAnimationFrame(raf.current)
    set(0)
  }

  function revealNow() {
    done.current = true
    cancelAnimationFrame(raf.current)
    set(1)
    onComplete()
  }

  return (
    <button
      ref={ref}
      type="button"
      tabIndex={active ? 0 : -1}
      className="s1-hold"
      data-print="hide"
      aria-label="Hold to reveal your grade"
      aria-describedby={describedBy}
      style={{ ["--hb" as string]: heartbeat }}
      onPointerDown={start}
      onPointerUp={stop}
      onPointerLeave={stop}
      onPointerCancel={stop}
      onKeyDown={(e) => {
        if ((e.key === "Enter" || e.key === " ") && !e.repeat && active && !done.current) {
          e.preventDefault()
          revealNow()
        }
      }}
      onClick={(e) => {
        if (e.detail === 0 && active && !done.current) revealNow()
      }}
    >
      <span>Hold</span>
    </button>
  )
}
