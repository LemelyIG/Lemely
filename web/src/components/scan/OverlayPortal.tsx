/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { ReactNode } from "react"
import { createPortal } from "react-dom"

/**
 * Render a full-viewport overlay into `document.body`, as `modal.tsx` does.
 *
 * A `position: fixed` overlay sizes to the nearest ancestor that has a transform, filter or
 * `contain`, not to the viewport. Screens animate in with a transform, so an overlay left inside
 * one collapses with it (L6 re-review C1). Out here it depends on no ancestor's styling.
 */
export function OverlayPortal({ children }: { children: ReactNode }) {
  // No document means a server render (tests): the portal cannot exist, so render in place.
  if (typeof document === "undefined") return <>{children}</>
  return createPortal(children, document.body)
}
