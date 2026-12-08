/*
 * L11 · one save in flight per switch key. `inflight` is a ref's Set, so the
 * guard is synchronous: a second press in the same tick is ignored rather
 * than sent, and a failure always reaches `onError` (mutateAsync keeps every
 * call's outcome; mutate's per-call callbacks are dropped when calls overlap).
 */
export interface SaveHooks {
  onStart: () => void
  onError: (error: unknown) => void
  onSettled: () => void
}

/** Resolves true when a request was sent, false when the press was ignored. */
export async function runGuardedSave(
  inflight: Set<string>,
  key: string,
  send: () => Promise<unknown>,
  hooks: SaveHooks,
): Promise<boolean> {
  if (inflight.has(key)) return false
  inflight.add(key)
  hooks.onStart()
  try {
    await send()
  } catch (error) {
    hooks.onError(error)
  } finally {
    inflight.delete(key)
    hooks.onSettled()
  }
  return true
}
