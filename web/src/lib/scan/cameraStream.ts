export interface TorchState {
  available: boolean
  on: boolean
}

/** Re-probing torch support must not reset the lit state: the LED stays on in hardware. */
export function torchAfterProbe(prev: TorchState, available: boolean): TorchState {
  return { available, on: available ? prev.on : false }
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
