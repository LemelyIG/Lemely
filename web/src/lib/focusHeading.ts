import { useEffect } from "react"
import { NavigationType, useLocation, useNavigationType } from "react-router-dom"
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
  focus(options?: { preventScroll?: boolean }): void
}

export interface HeadingRoot {
  querySelector(selector: string): HeadingLike | null
}

export interface FocusEnv {
  body: unknown
  active(): unknown
  /** Calls `onChange` when the root's content changes; returns the stop function. */
  watch(onChange: () => void): () => void
  /** Calls `onFocus` when focus moves to an element. */
  watchFocus(onFocus: () => void): () => void
  /** Calls `fn` once the waiting window is over; returns the cancel function. */
  after(fn: () => void): () => void
}

/** Returns a cancel function. The first h1 to appear gets focus; a replacement only when focus was left at BODY. */
export function focusHeadingWhenReady(root: HeadingRoot, env: FocusEnv): () => void {
  let focused: HeadingLike | null = null
  let initialCancelled = false
  const stopFocus = root.querySelector("h1") ? () => {} : env.watchFocus(() => {
    const active = env.active()
    if (!focused && active !== null && active !== env.body) initialCancelled = true
  })
  const attempt = () => {
    if (initialCancelled) return
    const h1 = root.querySelector("h1")
    if (!h1 || h1 === focused) return
    if (focused) {
      // Only follow a swapped heading when its predecessor is gone and the user has not moved on.
      const active = env.active()
      if (focused.isConnected || (active !== null && active !== env.body)) return
    }
    if (!h1.hasAttribute("tabindex")) h1.setAttribute("tabindex", "-1")
    // preventScroll: ScrollRestoration has already placed the page; focusing must not scroll it again.
    focused = h1
    h1.focus({ preventScroll: true })
  }
  const stopWatching = env.watch(attempt)
  const stop = () => {
    stopWatching()
    stopFocus()
  }
  const stopTimer = env.after(stop)
  attempt()
  return () => {
    stop()
    stopTimer()
  }
}

const WINDOW_MS = 4000

/*
 * Only a PUSH is a deliberate switch. react-router rebuilds `location.state` from `history.state` on
 * Back, Forward, swipe-back and reload (all POP), so the flag alone would pull focus on those too.
 */
export function shouldFocusHeading(navigationType: NavigationType, state: unknown): boolean {
  return navigationType === NavigationType.Push && wantsHeadingFocus(state)
}

/** The slice of `window` the DOM wiring uses, so it is testable with a fake. */
export interface FocusWindow {
  MutationObserver: typeof MutationObserver
  setTimeout: Window["setTimeout"]
  clearTimeout: Window["clearTimeout"]
}

/** Watches `main` (by id) for the new page's h1 and focuses it; returns a cancel function. */
export function focusMainHeading(doc: Document, win: FocusWindow): () => void {
  const main = doc.getElementById(MAIN_CONTENT_ID)
  if (!main) return () => {}
  let observer: MutationObserver | null = null
  return focusHeadingWhenReady(main, {
    body: doc.body,
    active: () => doc.activeElement,
    watch(onChange) {
      observer = new win.MutationObserver(onChange)
      observer.observe(main, { childList: true, subtree: true })
      return () => observer?.disconnect()
    },
    watchFocus(onFocus) {
      doc.addEventListener("focusin", onFocus)
      return () => doc.removeEventListener("focusin", onFocus)
    },
    after(fn) {
      const id = win.setTimeout(fn, WINDOW_MS)
      return () => win.clearTimeout(id)
    },
  })
}

/** Mount once in a shell: acts on a PUSH navigation that carries FOCUS_HEADING_STATE. */
export function useFocusHeadingAfterSwitch(): void {
  const { key, state } = useLocation()
  const navigationType = useNavigationType()
  useEffect(() => {
    if (!shouldFocusHeading(navigationType, state)) return
    return focusMainHeading(document, window)
    // The location key identifies the navigation; `state` and the type ride with it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}
