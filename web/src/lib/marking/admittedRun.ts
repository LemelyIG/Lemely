/**
 * Yield a run's frames, calling `onAdmitted` once, just before the first one.
 *
 * A run's first frame is the server's proof that it admitted the run. Following progress
 * earlier would read the previous run's terminal snapshot ("failed") and end the follow
 * before the new run exists, so the follower is restarted only from here. A run that is
 * refused or fails before any frame never calls it. A refused claim that the server answers
 * with an error frame does call it: that frame is a frame, and the caller restarts the follower
 * once more for the failure it carries.
 */
export async function* whenAdmitted<T>(frames: AsyncIterable<T>, onAdmitted: () => void): AsyncGenerator<T> {
  let admitted = false
  for await (const frame of frames) {
    if (!admitted) {
      admitted = true
      onAdmitted()
    }
    yield frame
  }
}
