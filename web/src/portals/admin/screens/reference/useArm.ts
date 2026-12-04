import { useEffect, useState } from "react"

/*
 * Click again to confirm. The first press arms the control and the second one
 * acts. It disarms after four seconds, when focus leaves it, and when what it
 * would act on changes, so a second press never confirms something the admin
 * did not see. A second press within half a second of arming is a double
 * click or a held key, not a decision, so it does nothing.
 */

export const ARM_RESET_MS = 4000
export const ARM_SETTLE_MS = 500

export interface Arm {
  /** Arms on the first press; runs `fire` on the second. */
  press(fire: () => void): void
  armed(): boolean
  reset(): void
  /** Disarms when `key` (what the press would act on) changes. */
  watch(key: string): void
  dispose(): void
}

export function createArm(onChange: (armed: boolean) => void): Arm {
  let armed = false
  let timer: ReturnType<typeof setTimeout> | null = null
  let watched: string | null = null
  let armedAt = 0

  const set = (next: boolean) => {
    if (timer !== null) clearTimeout(timer)
    timer = next ? setTimeout(() => set(false), ARM_RESET_MS) : null
    if (armed === next) return
    armed = next
    onChange(next)
  }

  return {
    press(fire) {
      if (!armed) {
        armedAt = Date.now()
        return set(true)
      }
      if (Date.now() - armedAt < ARM_SETTLE_MS) return
      set(false)
      fire()
    },
    armed: () => armed,
    reset: () => set(false),
    watch(key) {
      if (watched !== null && key !== watched) set(false)
      watched = key
    },
    dispose() {
      if (timer !== null) clearTimeout(timer)
      timer = null
    },
  }
}

/** `createArm` for one control. `key` names what it acts on. */
export function useArm(key = ""): { armed: boolean; press: (fire: () => void) => void; reset: () => void } {
  const [armed, setArmed] = useState(false)
  const [arm] = useState(() => createArm(setArmed))
  useEffect(() => arm.watch(key), [arm, key])
  useEffect(() => () => arm.dispose(), [arm])
  return { armed, press: arm.press, reset: arm.reset }
}

/** A key held down presses a button again and again; only the first press counts. */
export function stopRepeat(event: { repeat: boolean; preventDefault(): void }): void {
  if (event.repeat) event.preventDefault()
}
