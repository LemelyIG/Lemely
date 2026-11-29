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
  if (typeof document === "undefined") return null
  return createPortal(children, document.body)
}
