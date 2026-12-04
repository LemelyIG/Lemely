import { useEffect, useRef, useState } from "react"
import { useBlocker } from "react-router-dom"
import { registerUnsaved } from "@/lib/adminEnvSwitch"

/*
 * While something is unsaved (an open edit, a running upload), nothing loses
 * it without the admin saying so: the environment switch is refused, the
 * browser asks before the tab closes, and leaving the screen or pressing Back
 * waits on a confirm in the sheet itself.
 */

/** Asks before the tab closes, while `unsaved()` says so. */
export function watchUnload(target: EventTarget, unsaved: () => boolean): () => void {
  const ask = (event: Event) => {
    if (!unsaved()) return
    event.preventDefault()
    // Older browsers ask only when this is set.
    ;(event as BeforeUnloadEvent).returnValue = ""
  }
  target.addEventListener("beforeunload", ask)
  return () => target.removeEventListener("beforeunload", ask)
}

interface Place {
  pathname: string
  search: string
}

/** Another screen, dataset or view; not a navigation back to where it already is. */
export function leaving(current: Place, next: Place): boolean {
  return current.pathname !== next.pathname || current.search !== next.search
}

export interface UnsavedGuard {
  /** Leaving was asked for and waits on the admin. */
  asking: boolean
  /** Runs `go` now, or after the admin confirms while something is unsaved. */
  leave: (go: () => void) => void
  /** Leave anyway: runs what was waiting, and `discard`. */
  confirm: () => void
  stay: () => void
}

/** `discard` runs when the admin confirms leaving: it closes what held the unsaved work. */
export function useUnsaved(unsaved: boolean, discard?: () => void): UnsavedGuard {
  const current = useRef(unsaved)
  useEffect(() => {
    current.current = unsaved
  })
  useEffect(() => registerUnsaved(() => current.current), [])
  useEffect(() => watchUnload(window, () => current.current), [])
  const blocker = useBlocker(({ currentLocation, nextLocation }) => current.current && leaving(currentLocation, nextLocation))
  const [waiting, setWaiting] = useState<{ go: () => void } | null>(null)
  const blocked = blocker.state === "blocked"
  return {
    asking: blocked || waiting !== null,
    leave: (go) => (current.current ? setWaiting({ go }) : go()),
    confirm: () => {
      setWaiting(null)
      if (blocked) {
        discard?.()
        blocker.proceed()
      } else waiting?.go()
    },
    stay: () => {
      setWaiting(null)
      if (blocked) blocker.reset()
    },
  }
}
