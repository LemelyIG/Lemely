/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
// web/src/portals/student/screens/result/RevealFlight.tsx
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react"
import { Binny, type BinnyMood } from "@/components/redesign"
import type { GradeTier } from "./resultModel"
import {
  BINNY_BOX, HOP_EASING, TIMINGS, clampHop, flightUsable, freeZone, hopKeyframes, hopPlan, restPoint, type Point,
} from "./revealChoreography"

/** Where the stack is assumed to end when it cannot be measured (the phone mock). */
export const FALLBACK_STACK_BOTTOM = 440

/** Reads env(safe-area-inset-bottom) through a hidden probe: there is no shared custom property for it. */
function safeAreaBottom(): number {
  try {
    const probe = document.createElement("div")
    probe.style.cssText = "position:fixed;visibility:hidden;padding-bottom:env(safe-area-inset-bottom)"
    document.body.appendChild(probe)
    const value = Number.parseFloat(getComputedStyle(probe).paddingBottom) || 0
    probe.remove()
    return value
  } catch {
    return 0
  }
}

/**
 * Binny's celebration hops, inside the free zone below "See my result". Never
 * crosses the result stack. `phase` "out" fades him where he stands, then calls
 * `onGone`. The stack is measured here, in this effect: a parent's layout effect runs after its child's, so a
 * measurement taken there arrives one render too late. Reduced motion: he is placed at the rest point and fades instantly.
 */
export function RevealFlight({
  tier, mood, stackRef, active, leaving, reduced, onSettled, onGone,
}: {
  tier: GradeTier
  mood: BinnyMood
  /** The last control of the result stack ("See my result"): its bottom edge is where the free zone starts. */
  stackRef: RefObject<HTMLElement | null>
  active: boolean
  leaving: boolean
  reduced: boolean
  onSettled: () => void
  onGone: () => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const settledAt = useRef<Point | null>(null)
  // False when the screen leaves no free zone below the stack (a short landscape phone): no Binny at all.
  const [usable, setUsable] = useState(true)

  // Layout effect: Binny is placed off-screen or at rest before the first paint, never at the corner.
  useLayoutEffect(() => {
    const el = ref.current
    if (!active || !el) return
    const stage = el.parentElement?.getBoundingClientRect()
    const width = (stage?.width ?? 390) - BINNY_BOX.width
    const safeBottom = safeAreaBottom()
    const stackBottom = stackRef.current?.getBoundingClientRect?.().bottom ?? FALLBACK_STACK_BOTTOM
    const zone = freeZone({ stackBottom, viewportHeight: window.innerHeight, safeBottom })
    if (!flightUsable(zone)) {
      setUsable(false)
      onSettled()
      return
    }
    const rest = restPoint(zone, width)
    let cancelled = false
    const animations: Animation[] = []

    if (reduced) {
      el.style.transform = `translate(${rest.x}px, ${rest.y}px)`
      settledAt.current = rest
      onSettled()
      return
    }

    let cur: Point = { x: Math.round(width / 2), y: window.innerHeight + 56 }
    el.style.transform = `translate(${cur.x}px, ${cur.y}px)`
    const run = async () => {
      await new Promise((r) => setTimeout(r, TIMINGS.firstHopDelay))
      for (const hop of hopPlan(tier, rest, width)) {
        if (cancelled) return
        const to = { x: hop.x, y: Math.min(Math.max(hop.y, zone.top), zone.bottom) }
        const anim = el.animate(hopKeyframes(cur, to, clampHop(hop.height, cur, to, zone.top)), {
          duration: hop.duration, easing: HOP_EASING, fill: "forwards",
        })
        animations.push(anim)
        await anim.finished.catch(() => undefined)
        cur = to
        if (hop.pauseAfter) await new Promise((r) => setTimeout(r, hop.pauseAfter))
      }
      if (!cancelled) {
        settledAt.current = cur
        onSettled()
      }
    }
    void run()
    return () => {
      cancelled = true
      animations.forEach((a) => a.cancel())
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs once per activation
  }, [active, reduced])

  useEffect(() => {
    const el = ref.current
    if (!leaving) return
    if (!el || reduced) {
      onGone()
      return
    }
    const fade = el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: TIMINGS.fadeOut, easing: "ease-out", fill: "forwards" })
    void fade.finished.then(onGone, onGone)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs once per leave
  }, [leaving])

  if (!active || !usable) return null
  return (
    <div ref={ref} className="s1-fly" aria-hidden>
      <Binny mood={mood} size={BINNY_BOX.width} motion={settledAt.current && !leaving ? "idle" : "none"} aria-hidden />
    </div>
  )
}
