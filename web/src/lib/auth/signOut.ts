/*
 * A deliberate sign-out, the only session end allowed to delete a queued
 * paper. Expiry, a refused refresh and the access cut-off keep the queue:
 * each paper stays bound to its owner and waits for them to sign in again.
 *
 * Pure: the queue, the question and the session end are injected, so the
 * whole decision runs under vitest with no DOM, store or router.
 */
export interface DeliberateSignOutDeps {
  /** The student signed in right now, re-read at every step. */
  currentOwner: () => string | undefined
  /** How many papers, waiting or failed, this student has not sent yet. */
  unsentCount: (ownerId: string) => Promise<number>
  /** Ask the student. Resolves true for "Sign out anyway". */
  confirm: (count: number) => Promise<boolean>
  /** Work the sign-out implies that must wait for the answer, such as revoking devices. */
  beforeEnd?: () => Promise<void>
  /** Delete this student's papers, and nobody else's. */
  removePapers: (ownerId: string) => Promise<void>
  end: () => Promise<void>
}

/** Resolves true once the session has ended, false when the student kept it. */
export async function deliberateSignOut(deps: DeliberateSignOutDeps): Promise<boolean> {
  const ownerId = deps.currentOwner()
  const sameOwner = (): boolean => deps.currentOwner() === ownerId
  // A queue that cannot be read is not deleted from. Its papers stay bound to their owner.
  const count = ownerId ? await deps.unsentCount(ownerId).catch(() => 0) : 0
  if (!sameOwner()) return false
  if (ownerId && count > 0) {
    if (!(await deps.confirm(count)) || !sameOwner()) return false
  }
  await deps.beforeEnd?.()
  if (!sameOwner()) return false
  if (ownerId && count > 0) {
    // A failed delete must not trap the student in a session they asked to leave.
    await deps.removePapers(ownerId).catch(() => undefined)
    if (!sameOwner()) return false
  }
  await deps.end()
  return true
}
