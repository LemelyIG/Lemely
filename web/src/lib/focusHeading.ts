import { useEffect } from "react"
import { useLocation } from "react-router-dom"
import { MAIN_CONTENT_ID } from "@/components/ui/skip-link"

/*
 * Focus after a deliberate in-app switch (the parent's child switcher). The old page unmounts
 * with the focused control in it, so focus would fall to BODY and a keyboard user would have to
 * tab from the top of the document. The switch navigates with FOCUS_HEADING_STATE; the shell then
 * moves focus to the new page's h1 (WCAG 2.4.3), waiting for it if the page is still loading and
 * following it if a loading h1 is swapped for the loaded one.
 */

export const FOCUS_HEADING_STATE = { focusHeading: true } as const

export function wantsHeadingFocus(state: unknown): boolean {
  return typeof state === "object" && state !== null && (state as { focusHeading?: unknown }).focusHeading === true
}

/** The slice of an element the logic reads, so it is testable without a DOM. */
export interface HeadingLike {
  isConnected: boolean
  hasAttribute(name: string): boolean
  setAttribute(name: string, value: string): void
  focus(): void
}

export interface HeadingRoot {
  querySelector(selector: string): HeadingLike | null
}

export interface FocusEnv {
  body: unknown
  active(): unknown
  /** Calls `onChange` when the root's content changes; returns the stop function. */
  watch(onChange: () => void): () => void
  /** Calls `fn` once the waiting window is over; returns the cancel function. */
  after(fn: () => void): () => void
}

/** Returns a cancel function. The first h1 to appear gets focus; a replacement only when focus was left at BODY. */
export function focusHeadingWhenReady(root: HeadingRoot, env: FocusEnv): () => void {
  let focused: HeadingLike | null = null
  const attempt = () => {
    const h1 = root.querySelector("h1")
    if (!h1 || h1 === focused) return
    if (focused) {
      // Only follow a swapped heading when its predecessor is gone and the user has not moved on.
      const active = env.active()
      if (focused.isConnected || (active !== null && active !== env.body)) return
    }
    if (!h1.hasAttribute("tabindex")) h1.setAttribute("tabindex", "-1")
    h1.focus()
    focused = h1
  }
  const stopWatching = env.watch(attempt)
  const stopTimer = env.after(stopWatching)
  attempt()
  return () => {
    stopWatching()
    stopTimer()
  }
}

const WINDOW_MS = 4000

/** Mount once in a shell: acts on a navigation that carries FOCUS_HEADING_STATE. */
export function useFocusHeadingAfterSwitch(): void {
  const { key, state } = useLocation()
  useEffect(() => {
    if (!wantsHeadingFocus(state)) return
    const main = document.getElementById(MAIN_CONTENT_ID)
    if (!main) return
    let observer: MutationObserver | null = null
    return focusHeadingWhenReady(main, {
      body: document.body,
      active: () => document.activeElement,
      watch(onChange) {
        observer = new MutationObserver(onChange)
        observer.observe(main, { childList: true, subtree: true })
        return () => observer?.disconnect()
      },
      after(fn) {
        const id = window.setTimeout(fn, WINDOW_MS)
        return () => window.clearTimeout(id)
      },
    })
    // The location key identifies the navigation; `state` rides with it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}
