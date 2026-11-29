/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
// web/src/portals/student/screens/result/HoldButton.tsx
import { useEffect, useRef, type RefObject } from "react"
import { holdProgress } from "./revealChoreography"

/**
 * Press and hold for 900ms. Releasing early resets to 0. Enter or Space reveals at
 * once (the mock's keyboard path), so the reveal never needs a pointer.
 * Progress is reported every frame and written to `--hp` for the conic ring.
 */
export function HoldButton({
  onProgress, onComplete, heartbeat, buttonRef, active = true,
}: { onProgress: (p: number) => void; onComplete: () => void; heartbeat: string; buttonRef?: RefObject<HTMLButtonElement | null>; active?: boolean }) {
  const own = useRef<HTMLButtonElement>(null)
  const ref = buttonRef ?? own
  const raf = useRef(0)
  const done = useRef(false)

  useEffect(() => () => cancelAnimationFrame(raf.current), [])

  function set(p: number) {
    ref.current?.style.setProperty("--hp", String(p))
    onProgress(p)
  }

  function start(e: React.PointerEvent) {
    if (done.current) return
    e.preventDefault()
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
    cancelAnimationFrame(raf.current)
    set(0)
  }

  return (
    <button
      ref={ref}
      type="button"
      tabIndex={active ? 0 : -1}
      className="s1-hold"
      data-print="hide"
      aria-label="Hold to reveal your grade"
      style={{ ["--hb" as string]: heartbeat }}
      onPointerDown={start}
      onPointerUp={stop}
      onPointerLeave={stop}
      onPointerCancel={stop}
      onKeyDown={(e) => {
        if ((e.key === "Enter" || e.key === " ") && !e.repeat && !done.current) {
          e.preventDefault()
          done.current = true
          set(1)
          onComplete()
        }
      }}
    >
      <span>Hold</span>
    </button>
  )
}
