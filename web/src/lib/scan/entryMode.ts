/* Where the flow opens, and which input a device gets. Camera failure names live in cameraErrors.ts
 * (kept apart so the app shell, which only asks the input rule, does not carry the copy). */

import { useSyncExternalStore } from "react"

type MatchMedia = (query: string) => MediaQueryList

const COARSE = "(pointer: coarse)"

/** Desktop never gets a camera: only a coarse pointer (phone, tablet) does. A missing or
 * broken matchMedia reads as desktop, so the flow still opens on upload. */
export function cameraAllowed(matchMedia?: MatchMedia): boolean {
  try {
    return Boolean(matchMedia?.(COARSE)?.matches)
  } catch {
    return false
  }
}

export function entryMode(matchMedia?: MatchMedia): "camera" | "upload" {
  return cameraAllowed(matchMedia) ? "camera" : "upload"
}

function currentMatchMedia(): MatchMedia | undefined {
  return typeof window === "undefined" ? undefined : window.matchMedia?.bind(window)
}

function readCameraAllowed(): boolean {
  return cameraAllowed(currentMatchMedia())
}

export function subscribePointer(onChange: () => void): () => void {
  let mql: MediaQueryList | undefined
  try {
    mql = currentMatchMedia()?.(COARSE)
  } catch {
    // no media query support: nothing to follow
  }
  mql?.addEventListener?.("change", onChange)
  return () => mql?.removeEventListener?.("change", onChange)
}

/**
 * The one input rule of the scan flow. True on a phone or tablet (coarse pointer): camera
 * and a plain file picker, never a drop target. False on desktop, even in a narrow window:
 * a drop target and a file picker, never a camera. Never keyed on viewport width.
 * Every scan screen asks here rather than reading the media query itself.
 */
export function useCameraAllowed(): boolean {
  return useSyncExternalStore(subscribePointer, readCameraAllowed, readCameraAllowed)
}
