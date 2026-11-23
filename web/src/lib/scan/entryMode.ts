/* Where the flow opens, and what a camera failure is called (mock "Camera blocked": same
 * layout, other titles). Replaces lib/scanSource.ts and CameraCapture's describeCameraError. */

type MatchMedia = (query: string) => MediaQueryList

/** Desktop never gets a camera: only a coarse pointer (phone, tablet) does. A missing or
 * broken matchMedia reads as desktop, so the flow still opens on upload. */
export function cameraAllowed(matchMedia?: MatchMedia): boolean {
  try {
    return Boolean(matchMedia?.("(pointer: coarse)")?.matches)
  } catch {
    return false
  }
}

export function entryMode(matchMedia?: MatchMedia): "camera" | "upload" {
  return cameraAllowed(matchMedia) ? "camera" : "upload"
}

export type CameraErrorKind = "blocked" | "none" | "in_use" | "insecure" | "interrupted" | "other"

/** getUserMedia rejects with a DOMException, but one raised in another realm (an iframe,
 * a polyfill) fails `instanceof`, so the name is read off any error-like object. */
function errorName(err: unknown): string | null {
  if (typeof err !== "object" || err === null) return null
  const name = (err as { name?: unknown }).name
  return typeof name === "string" ? name : null
}

export function cameraErrorKind(err: unknown): CameraErrorKind {
  if (err === "no-getusermedia") return "insecure"
  switch (errorName(err)) {
    case "NotAllowedError":
    case "PermissionDeniedError":
      return "blocked"
    case "NotFoundError":
    case "OverconstrainedError":
      return "none"
    case "NotReadableError":
    case "TrackStartError":
      return "in_use"
    case "SecurityError":
      return "insecure"
    case "AbortError":
      return "interrupted"
    default:
      return "other"
  }
}

export const CAMERA_ERROR_COPY: Record<CameraErrorKind, { title: string; body: string }> = {
  blocked: { title: "Camera is blocked", body: "Allow camera access for Lemely in your browser settings, then try again." },
  none: { title: "No camera found", body: "This device has no camera Lemely can use. Upload a file instead." },
  in_use: { title: "Camera in use by another app", body: "Close the other app, then try again." },
  insecure: { title: "Camera needs a secure connection", body: "Open Lemely over https to use the camera." },
  interrupted: { title: "Camera stopped", body: "The camera was interrupted. Try again." },
  other: { title: "Camera didn’t start", body: "Something stopped the camera. Try again." },
}
