import { errorName } from "./cameraErrors"

/** What the scan camera asks getUserMedia for, best first. A bare `facingMode` leaves the size to the
 * device, and a phone then often answers 640x480, which blurs handwriting. The first request names a
 * size no sensor reaches, as an `ideal` (never exact): the browser then picks the largest mode the
 * rear camera has. Both axes get the same number so the answer does not depend on which way up the
 * phone is held (Android reports the sensor's own landscape frame to constraints). The rest are
 * the same ask with less in it, for the devices that throw on the one before. */
export const REAR_CAMERA_REQUESTS: readonly MediaStreamConstraints[] = [
  { video: { facingMode: "environment", width: { ideal: 4096 }, height: { ideal: 4096 } } },
  { video: { facingMode: "environment" } },
  { video: true },
]

/** The errors that asking again cannot fix: the person said no, or the page may not use a camera. */
const FINAL_ERRORS = new Set(["NotAllowedError", "PermissionDeniedError", "SecurityError"])

/** The rear camera at the best size the device allows. Any other failure than a refusal is read as
 * "this device cannot do that ask" (OverconstrainedError, a legacy TypeError, a camera that will not
 * start at 4K: NotReadableError, AbortError) and the next, smaller request is tried, so no device
 * loses its camera over resolution. The last error is the one thrown. */
export async function openRearCamera(devices: Pick<MediaDevices, "getUserMedia">): Promise<MediaStream> {
  let last: unknown
  for (const request of REAR_CAMERA_REQUESTS) {
    try {
      return await devices.getUserMedia(request)
    } catch (err) {
      if (FINAL_ERRORS.has(errorName(err) ?? "")) throw err
      last = err
    }
  }
  throw last
}

export interface TorchState {
  available: boolean
  on: boolean
}

/** Re-probing the same stream must not reset the lit state (the LED stays on in hardware),
 * but a new stream always starts with the torch off. */
export function torchAfterProbe(prev: TorchState, available: boolean, freshStream = false): TorchState {
  return { available, on: available && !freshStream ? prev.on : false }
}

/** Stop the stream and call `onEnded` once if a track ends on its own (permission revoked,
 * camera taken by another app, backgrounding). Returns a disposer that detaches the listeners. */
export function watchTrackEnded(stream: MediaStream, onEnded: () => void): () => void {
  const tracks = stream.getTracks()
  let fired = false
  const handler = (): void => {
    if (fired) return
    fired = true
    tracks.forEach((t) => t.stop())
    onEnded()
  }
  tracks.forEach((t) => t.addEventListener("ended", handler))
  return () => tracks.forEach((t) => t.removeEventListener("ended", handler))
}
