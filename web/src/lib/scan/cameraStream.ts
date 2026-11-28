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
