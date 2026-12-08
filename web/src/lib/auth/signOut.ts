/*
 * A deliberate sign-out, the only session end allowed to delete a queued
 * paper, and only the papers this student agreed to lose. Expiry, a refused
 * refresh, a stranded session, the access cut-off and a device revoke keep the
 * queue (`endSession` never touches it): each paper stays bound to its owner and
 * waits for them to sign in again.
 *
 * Pure: the queue, the question and the session end are injected, so the
 * whole decision runs under vitest with no DOM, store or router.
 */
export interface DeliberateSignOutDeps {
  /** The student signed in right now, re-read at every step. */
  currentOwner: () => string | undefined
  /** The papers, waiting or failed, this student has not sent yet. */
  unsentIds: (ownerId: string) => Promise<readonly string[]>
  /** Ask the student. Resolves true for "Sign out anyway". */
  confirm: (count: number) => Promise<boolean>
  /** Work the sign-out implies that must wait for the answer, such as revoking devices.
   * Revoking this device ends the session itself, so `end` may find nothing left to end. */
  beforeEnd?: () => Promise<void>
  /** Delete the papers the student was asked about, and no others: not another student's,
   * and not one queued after the question was counted. */
  removePapers: (ownerId: string, ids: readonly string[]) => Promise<void>
  end: () => Promise<void>
}

/** Resolves true once the student has signed out, false when they kept the session or another account took over. */
export async function deliberateSignOut(deps: DeliberateSignOutDeps): Promise<boolean> {
  const ownerId = deps.currentOwner()
  const sameOwner = (): boolean => deps.currentOwner() === ownerId
  // Nobody signed in, or the same student: only another account signed in since is a reason to stop.
  const anotherAccount = (): boolean => {
    const now = deps.currentOwner()
    return now !== undefined && now !== ownerId
  }
  // A queue that cannot be read is not deleted from. Its papers stay bound to their owner.
  const counted: readonly string[] = ownerId ? await deps.unsentIds(ownerId).catch(() => []) : []
  if (!sameOwner()) return false
  if (ownerId && counted.length > 0) {
    if (!(await deps.confirm(counted.length)) || !sameOwner()) return false
  }
  await deps.beforeEnd?.()
  // Revoking this device may already have ended the session. The student still confirmed
  // the removal, so it goes ahead; only a different account signing in stops it.
  if (anotherAccount()) return false
  if (ownerId && counted.length > 0) {
    // A failed delete must not trap the student in a session they asked to leave.
    await deps.removePapers(ownerId, counted).catch(() => undefined)
    if (anotherAccount()) return false
  }
  // The session may be gone already (see `beforeEnd`): end it only while it is still this student's.
  if (sameOwner()) await deps.end()
  return true
}
