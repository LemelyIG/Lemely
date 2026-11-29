import { whenAdmitted } from "@/lib/marking/admittedRun"
import type { StudentCorrectFrame } from "@/lib/studentTypes"

export const NO_REASON_MESSAGE = "The marking pipeline stopped and didn't report a reason."

export type RunOutcome =
  | { kind: "complete"; frame: StudentCorrectFrame }
  /** The server said the run failed (an `error` or `warning` frame). */
  | { kind: "failed"; message: string }
  /** The stream ended with no result: not a failure, progress keeps being followed. */
  | { kind: "ended" }

/**
 * Drive one marking run from the frames of `POST /student/correct`.
 *
 * `restartFollower` re-opens the board's progress follower. It is called only once the server
 * has admitted the run (its first frame): before that the newest snapshot is the previous run's
 * "failed", which would end the follow at once. A failure frame restarts it again, so the board
 * reads the failed snapshot. A run refused before any frame rejects and never restarts it.
 * Every other frame goes to `onFrame`, the complete one included.
 */
export async function driveRun(deps: {
  frames: AsyncIterable<StudentCorrectFrame>
  restartFollower: () => void
  onFrame: (frame: StudentCorrectFrame) => void
}): Promise<RunOutcome> {
  for await (const frame of whenAdmitted(deps.frames, deps.restartFollower)) {
    if (frame.type === "warning" || frame.type === "error") {
      deps.restartFollower()
      return { kind: "failed", message: frame.message ?? NO_REASON_MESSAGE }
    }
    deps.onFrame(frame)
    if (frame.type === "marking_progress" && frame.phase === "complete") return { kind: "complete", frame }
  }
  return { kind: "ended" }
}
