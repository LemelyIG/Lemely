import { MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import type { AdminEnv } from "@/lib/adminEnv"

const EASE_EXPO = "cubic-bezier(0.16, 1, 0.3, 1)"
const WAVE_COLOR: Record<AdminEnv, string> = {
  staging: "var(--md-primary)",
  production: "var(--admin-danger)",
}

/** One calm wave from the pressed control. On `body`, so the remount cannot cut it short. */
export function playWave(origin: DOMRect, next: AdminEnv, reduced: boolean): void {
  if (reduced) return
  const color = WAVE_COLOR[next]
  const wave = document.createElement("div")
  wave.className = "lm-admin-wave"
  wave.style.left = `${origin.left + origin.width / 2}px`
  wave.style.top = `${origin.top + origin.height / 2}px`
  wave.style.background =
    `radial-gradient(circle, color-mix(in oklab, ${color} 9%, transparent) 0, ` +
    `color-mix(in oklab, ${color} 5%, transparent) 42%, transparent 50%)`
  document.body.appendChild(wave)
  const animation = wave.animate(
    [
      { transform: "scale(0)", opacity: 1 },
      { transform: "scale(1)", opacity: 0 },
    ],
    { duration: 650, easing: EASE_EXPO, fill: "both" },
  )
  animation.onfinish = () => wave.remove()
}

/** Fade the page's main content; `null` when there is nothing to animate. */
export function fadeContent(direction: "in" | "out", reduced: boolean): Animation | null {
  if (reduced) return null
  const content = document.getElementById(MAIN_CONTENT_ID)
  if (!content) return null
  return direction === "out"
    ? content.animate([{ opacity: 1 }, { opacity: 0 }], {
        duration: 110,
        easing: "cubic-bezier(0.4, 0, 1, 1)",
        fill: "forwards",
      })
    : content.animate(
        [
          { opacity: 0, transform: "translateY(4px)" },
          { opacity: 1, transform: "none" },
        ],
        { duration: 260, easing: EASE_EXPO },
      )
}

/** The danger bar's stripe runs once as the bar opens. */
export function marchStripe(reduced: boolean): void {
  if (reduced) return
  document
    .querySelector(".lm-admin-stripe")
    ?.animate([{ backgroundPosition: "-170px 0" }, { backgroundPosition: "0 0" }], {
      duration: 800,
      easing: EASE_EXPO,
    })
}

// Survives the remount a switch causes; the switch mounted next consumes it.
let arriving = false

export function markArrival(value: boolean): void {
  arriving = value
}

export function takeArrival(): boolean {
  const was = arriving
  arriving = false
  return was
}
