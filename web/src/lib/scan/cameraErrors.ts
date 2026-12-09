/* What a camera failure is called (mock "Camera blocked": same layout, other titles). */

/** A retry cannot fix a missing camera or a page the browser will not give one to. */
export function cameraRetryable(kind: CameraErrorKind): boolean {
  return kind !== "none" && kind !== "insecure"
}

export type CameraErrorKind = "blocked" | "none" | "in_use" | "insecure" | "interrupted" | "other"

/** getUserMedia rejects with a DOMException, but one raised in another realm (an iframe,
 * a polyfill) fails `instanceof`, so the name is read off any error-like object. */
export function errorName(err: unknown): string | null {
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
  blocked: { title: "Camera is blocked", body: "Lemely isn’t allowed to use your camera. Allow it in your browser’s settings, then try again." },
  none: { title: "No camera found", body: "This device doesn’t have a camera Lemely can use. Choose a file or photos from your device instead." },
  in_use: { title: "Camera in use by another app", body: "Close the other app, then try again." },
  insecure: { title: "Camera isn’t available here", body: "Lemely can’t use your camera on this page. Choose a file or photos from your device instead." },
  interrupted: { title: "Camera stopped", body: "The camera switched off by itself. Try again." },
  other: { title: "Camera didn’t start", body: "Something stopped the camera. Try again." },
}
