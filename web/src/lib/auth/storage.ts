/*
 * Local persistence for the auth device id and the current session. Both live
 * in localStorage (no server-side session store on the client) so a reload
 * keeps the user signed in and reuses the same device fingerprint across
 * logins (D1.11's 3-device-limit semantics rely on a stable device id).
 */

import { clearActingLead } from "@/lib/actingTeacher"
import { randomUuid } from "@/lib/uuid"
import { ADMIN_ENVS, activeEnv, isAdminHost, resolveEnv, subscribeAdminEnv, type AdminEnv } from "@/lib/adminEnv"
import { queryClientFor, replaceQueryClient } from "@/lib/queryClient"
import { persister } from "@/lib/offline/queryPersister"

const DEVICE_ID_KEY = "lemely.deviceId"
const SESSION_KEY = "lemely.session"

/**
 * Return the client's device fingerprint, minting one via `randomUuid()` on
 * first use and persisting it so every subsequent call (and every login)
 * reuses the same id.
 *
 * `randomUuid`, not `crypto.randomUUID` directly: this runs on the login path
 * before a session exists, and `crypto.randomUUID` is undefined outside a
 * secure context — over plain HTTP on a non-localhost origin the bare call
 * threw and took the whole sign-in with it. See `lib/uuid.ts`.
 */
export function getDeviceId(): string {
  const existing = localStorage.getItem(DEVICE_ID_KEY)
  if (existing) return existing
  const minted = randomUuid()
  localStorage.setItem(DEVICE_ID_KEY, minted)
  return minted
}

export interface Session {
  accessToken: string
  refreshToken: string | null
  userId: string
  role: string
}

/**
 * One key per admin environment; the plain key everywhere else. There is no
 * fallback between them: a token must only ever be read for the backend that
 * minted it.
 */
function sessionKey(env?: AdminEnv | null): string {
  const resolved = resolveEnv(env)
  return resolved === null ? SESSION_KEY : `${SESSION_KEY}.${resolved}`
}

/** The environments a session can exist in on this host. */
function sessionEnvs(): readonly (AdminEnv | null)[] {
  return isAdminHost() ? ADMIN_ENVS : [null]
}

/** Read the persisted session, or `null` if absent or unparseable. */
export function getSession(env?: AdminEnv | null): Session | null {
  return parseSession(localStorage.getItem(sessionKey(env)))
}

function parseSession(raw: string | null): Session | null {
  if (!raw) return null
  try {
    return JSON.parse(raw) as Session
  } catch {
    return null
  }
}

/** Holds a new value after each sign-out, so one can be noticed even if nobody was signed in. */
function endedKey(env: AdminEnv): string {
  return `${sessionKey(env)}.ended`
}

/**
 * One sign-in's identity. Every sign-in mints a new refresh token and a refresh
 * keeps it; a session without one cannot be refreshed, so its access token serves.
 */
function signInId(session: Session | null): string | null {
  return session && (session.refreshToken ?? session.accessToken)
}

/**
 * Which sign-in is in force in `env`, as a value to compare before and after a
 * wait. It survives a token refresh and changes on any sign-in or sign-out, in
 * this tab or another. Anything begun under a different value belongs to an
 * account that has gone. Constant off the admin host.
 */
export function sessionGeneration(env?: AdminEnv | null): string {
  const target = resolveEnv(env)
  if (target === null) return ""
  return JSON.stringify([localStorage.getItem(endedKey(target)), signInId(getSession(target))])
}

/** Whether anyone is signed in here, in any environment. */
export function hasAnySession(): boolean {
  return sessionEnvs().some((env) => getSession(env) !== null)
}

type SessionListener = (session: Session | null) => void

const listeners = new Set<SessionListener>()

/**
 * Observe session changes, returning an unsubscribe function.
 *
 * `lib/api.ts` writes here too — it stores a silently-refreshed token, and
 * clears the session when a refresh is refused — and it has no way to reach
 * React state. Without this, a session dropped mid-request left `AuthContext`
 * still holding the dead one, so the route guard kept rendering a portal in
 * which every single request failed.
 */
export function subscribeToSession(listener: SessionListener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Listeners mirror the active environment, so a change in the other one is not theirs to hear. */
function notify(session: Session | null, env: AdminEnv | null): void {
  if (env !== activeEnv()) return
  for (const listener of listeners) listener(session)
}

subscribeAdminEnv(() => notify(getSession(), activeEnv()))

/** Persist the session (JSON-serialized) for subsequent requests/reloads. */
export function setSession(session: Session, env?: AdminEnv | null): void {
  const target = resolveEnv(env)
  localStorage.setItem(sessionKey(target), JSON.stringify(session))
  notify(session, target)
}

/** localStorage key of the one-use post-verification `next` (`signupNext.ts`); a sign-out must
 * drop it so the next person on a shared device never inherits it. */
export const SIGNUP_NEXT_KEY = "lemely.signup.next"

/**
 * Drop the persisted session.
 *
 * Covers both a deliberate sign-out and `RequireAuth`/`api.ts` dropping a
 * dead one — but only a deliberate sign-out reaches here with the expiry
 * flag still unset. A dropped-dead session always calls `markSessionExpired`
 * in the same breath as this (see both call sites), so clearing the flag
 * here is never in tension with recording it: whichever of the two runs
 * second is what the flag ends up saying. Without this, a reader who signs
 * out, then later opens a portal URL directly, would still see "you were
 * signed out to keep your account safe" — a stale flag from an expiry that
 * may have happened tabs or days earlier, describing a sign-out that this
 * reader chose themselves (SHOULD-FIX 4).
 */
export function clearSession(env?: AdminEnv | null): void {
  const target = resolveEnv(env)
  // Whoever signs in next on this tab must not inherit the last person's "working as".
  clearActingLead()
  localStorage.removeItem(sessionKey(target))
  localStorage.removeItem(SIGNUP_NEXT_KEY)
  if (target !== null) {
    try {
      localStorage.setItem(endedKey(target), randomUuid())
    } catch {
      // Storage is full or refused: the session itself is already gone.
    }
  }
  notify(null, target)
  expired.delete(target)
}

/**
 * The other caches a signed-in reader leaves behind, beyond the session
 * itself — injectable for the same reason `uploadQueue.ts`'s own
 * `UploadQueueAdapter`/`DrainUploadQueueDeps` are: the real implementations
 * reach `indexedDB`, which this suite's Node environment (`vitest.config.ts`,
 * D3.20) does not have. See `endSession`'s own doc comment below for what
 * each of these guards against.
 */
export interface SessionCaches {
  clearQueries: (env: AdminEnv | null) => void
  // `unknown`, not `Promise<void>`: `persister.removeClient()`
  // (`Persister["removeClient"]` from `@tanstack/query-persist-client-core`)
  // is typed `Promisable<void>` (`void | PromiseLike<void>`), so the default
  // wiring below must fit that, not the other way around — `endSession` only
  // passes the result to `Promise.allSettled`, so the exact shape doesn't
  // otherwise matter.
  removePersistedQueries: () => unknown
}

const defaultSessionCaches: SessionCaches = {
  clearQueries: (env) => {
    queryClientFor(env).clear()
    if (env !== null) replaceQueryClient(env)
  },
  removePersistedQueries: () => persister.removeClient(),
}

/**
 * Full session teardown: `clearSession()` above, plus every other
 * session-scoped cache a reader leaves behind that must not survive onto the
 * next account on a shared device (H1, security review of the offline
 * persistence work).
 *
 * H1: the persisted react-query cache (`queryPersister.ts`) is keyed by a
 * fixed, not-user-scoped storage key with a 24h `maxAge` — without this, a
 * second student signing in on a shared school device would hydrate the
 * first student's profile/notifications/class-list from IndexedDB until each
 * query happened to refetch. `clearQueries` alone is not enough: it empties
 * the in-memory cache for *this* page instance, but leaves the IndexedDB blob
 * `PersistQueryClientProvider` would rehydrate from on the very next mount —
 * `removePersistedQueries` (`persister.removeClient()`) is what actually
 * drops that.
 *
 * Deliberately does NOT clear the offline upload queue (`uploadQueue.ts`). It
 * holds the scans a student has not sent yet, each bound to its owner, and a
 * session that ends on its own — expiry (`RequireAuth.tsx`), a refused silent
 * refresh (`api.ts`), the access cut-off (`main.tsx`), a device revoke
 * (`useDeviceApi.ts`) — must not cost them those papers: they wait, and send
 * only under their owner once that student signs in again (`drainUploadQueue`
 * skips a paper whose owner is not the one signed in). The only thing that
 * deletes papers is a deliberate sign-out the student confirmed
 * (`signOut.ts`), and then only their own.
 *
 * Every session-end path calls this instead of duplicating the cleanup, so no
 * future one can forget the query caches. `clearQueries` is synchronous;
 * `removePersistedQueries` starts immediately and the returned promise settles
 * once it has (it never rejects). A redirect render and a refused refresh do
 * not wait for it; a sign-out click awaits it before navigating to the sign-in
 * screen. A failure here must not block any of them.
 *
 * Deliberately does NOT clear `THEME_STORAGE_KEY` ("lemely.theme", `lib/
 * theme/theme.ts`): the Appearance setting is a device preference, not
 * session data — the same distinction `getDeviceId` above draws for the
 * device fingerprint. A reader who chose Dark should still see Dark on the
 * sign-in screen this function's own caller is about to render, and after
 * the next reader signs in on the same device.
 */
export function endSession(caches: SessionCaches = defaultSessionCaches, env?: AdminEnv | null): Promise<void> {
  const target = resolveEnv(env)
  clearSession(target)
  caches.clearQueries(target)
  // Started here, synchronously, whether or not anyone waits. The returned
  // promise settles when it has, and never rejects: a caller that wants
  // to navigate only after the caches are gone (a sign-out click) can await
  // it, and a failure still must not block that navigation.
  return Promise.allSettled([caches.removePersistedQueries()]).then(() => undefined)
}

/** Which sign-in is in force in each environment of this host, on every host. */
export type SignIns = ReadonlyMap<AdminEnv | null, string>

function signInMark(env: AdminEnv | null): string {
  return JSON.stringify([sessionGeneration(env), signInId(getSession(env))])
}

/** Taken when a sign-out is asked for and carried out after a wait (see `endSessionsFrom`). */
export function signInsNow(): SignIns {
  return new Map(sessionEnvs().map((env) => [env, signInMark(env)]))
}

/**
 * Carry out a sign-out asked for when `taken` was read: end every session that
 * is still that sign-in, or has ended meanwhile. An account signed in since then
 * (here or in another tab) is someone's later word and stays.
 */
export function endSessionsFrom(taken: SignIns, caches: SessionCaches = defaultSessionCaches): Promise<void> {
  const ending: (AdminEnv | null)[] = []
  for (const env of sessionEnvs()) {
    if (getSession(env) === null) {
      // Already over: drop what it left on screen, but write no new end. Another
      // tab may be signing in here, and a new end would refuse that sign-in.
      caches.clearQueries(env)
      expired.delete(env)
    } else if (signInMark(env) === taken.get(env)) {
      ending.push(env)
    }
  }
  return endInOrder(ending, caches)
}

/** The active one last: its notification must find every session already gone. */
function endInOrder(envs: readonly (AdminEnv | null)[], caches: SessionCaches): Promise<void> {
  const ordered = [...envs].sort((a, b) => Number(a === activeEnv()) - Number(b === activeEnv()))
  return Promise.all(ordered.map((env) => endSession(caches, env))).then(() => undefined)
}

/**
 * Sign out everywhere on this host, now: both admin environments, or the one
 * session elsewhere. Unlike `endSessionsFrom`, an environment with nobody in it
 * is ended too, so a sign-in still in flight from before this is refused.
 */
export function endAllSessions(caches: SessionCaches = defaultSessionCaches): Promise<void> {
  return endInOrder(sessionEnvs(), caches)
}

/*
 * Another tab changed who is signed in.
 *
 * `localStorage` is shared by every tab and `sessionStorage` is not, so the session can change
 * underneath a tab that is mid-way through "working as" someone, or simply holding the previous
 * person's cache. This tab hears of it only through the `storage` event. When the user id in the
 * session changes (a different person signed in, or the session was removed), this tab forgets
 * who it was acting for, drops its in-memory and persisted query cache so none of the previous
 * person's data can be shown to the next, and tells `AuthContext`, which is how a signed-out tab
 * reaches the sign-in screen. A token refresh keeps the same user id and does nothing here.
 */

/** The user id inside a raw stored session, or `null` when absent or unreadable. */
export function sessionUserIdOf(raw: string | null): string | null {
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as { userId?: unknown }
    return typeof parsed.userId === "string" ? parsed.userId : null
  } catch {
    return null
  }
}

export interface SessionStorageChange {
  key: string | null
  oldValue: string | null
  newValue: string | null
}

/**
 * Handle one `storage` event. Exported (with injectable caches) so the rule can be tested without
 * a second tab. A `null` key means the whole store was cleared, which is a change.
 */
export function handleSessionStorageEvent(
  event: SessionStorageChange,
  caches: SessionCaches = defaultSessionCaches,
): boolean {
  if (event.key !== null && event.key !== SESSION_KEY) return false
  const before = sessionUserIdOf(event.oldValue)
  const after = sessionUserIdOf(event.newValue)
  if (event.key !== null && before === after) return false
  clearActingLead()
  caches.clearQueries(null)
  void Promise.resolve(caches.removePersistedQueries()).catch(() => undefined)
  notify(getSession(null), null)
  return true
}

// The admin host keeps one session per environment and listens in `onOtherTab` below.
if (typeof window !== "undefined" && !isAdminHost()) {
  window.addEventListener("storage", (event) => {
    // Only `localStorage` carries the session; `sessionStorage` events (the acting choice) are this tab's own.
    if (event.storageArea !== null && event.storageArea !== window.localStorage) return
    handleSessionStorageEvent(event)
  })
}

/*
 * Whether the session that just ended did so because it expired, rather than
 * because the user chose to sign out — the difference between "Signed out" and
 * "Your session expired, please sign in again", which is the whole point of
 * telling them. Deliberately in memory rather than storage: it describes this
 * navigation only, and a stale flag surfacing on a later visit would be a lie.
 * Keyed by environment: an entry means that environment's session expired.
 *
 * `role` is the role of the session that just expired.
 *
 * `undefined` either because nothing has expired, or because the caller did
 * not pass one — `role` is an optional parameter on `markSessionExpired` so
 * a caller with no role in hand still compiles and behaves as before. Both
 * real call sites today do pass it (`RequireAuth.tsx` from the stranded
 * session, `api.ts` from the session a refused refresh is about to clear),
 * so `undefined` here means "nothing expired" in practice; the fallback
 * exists for the next caller. `loginPathForRole` treats an unknown role the
 * same as any other it does not recognise: the email+password form, which is
 * the only sign-in screen a reader can always use regardless of which role
 * they were.
 */
const expired = new Map<AdminEnv | null, { role: string | undefined }>()

/** Record that the session ended by expiry (called when a refresh is
 * refused, or when `RequireAuth` finds a stranded session on mount), and
 * which role it belonged to when the caller knows it. */
export function markSessionExpired(role?: string, env?: AdminEnv | null): void {
  expired.set(resolveEnv(env), { role })
}

/**
 * Read and clear the expiry flag, so the notice shows once.
 *
 * Returns a bare `boolean`, unchanged by this fix — `tests/unit/
 * sessionRefresh.test.ts` (P6, predates this PR, out of its file scope)
 * asserts this exact return type directly, and `Login.tsx` only ever needed
 * the boolean in the first place: the email+password form is the same
 * screen regardless of which role expired. `role` is consumed alongside it
 * (below) whether or not a caller reads it first, so a `takeSessionExpired`
 * with no matching `peekExpiredRole` call still leaves nothing stale behind.
 */
export function takeSessionExpired(env?: AdminEnv | null): boolean {
  return expired.delete(resolveEnv(env))
}

/**
 * Read the expiry flag without clearing it.
 *
 * Two readers need two different reads of the same bit. `Login.tsx` and
 * `SessionEnded` both want `takeSessionExpired`: each reads once on mount to
 * decide whether to show the notice, and must consume the flag so a later
 * remount (its own, or the other screen's, whichever a reader reaches
 * second) does not show it a second time for the same expiry. `RequireAuth`
 * cannot use that same consuming read — it renders on every navigation
 * inside a guarded subtree, not once, and it is asking a different question
 * ("did `api.ts`'s silent refresh just get refused, mid-session, on this
 * very render?") than either screen's "show the notice now, on the screen
 * built to say so". Taking the flag there would clear it before the reader
 * ever reaches `/session-ended` or `/login` to see it — `peekSessionExpired`
 * lets `RequireAuth` route a dead session to `/session-ended` without
 * deciding, on its behalf, that the flag has been shown.
 */
export function peekSessionExpired(env?: AdminEnv | null): boolean {
  return expired.has(resolveEnv(env))
}

/**
 * Read the role recorded alongside the expiry flag, without clearing it.
 *
 * `SessionEnded` is the one caller (SHOULD-FIX 3): it needs the role a dead
 * session belonged to so `FullPageStateBody`'s `sign-in` action can resolve
 * through `loginPathForRole` even though `useAuth()`'s own `session` is
 * already `null` by the time it renders. Called *before*
 * `takeSessionExpired` in that same mount, not after — `takeSessionExpired`
 * clears the role together with the flag (see its own doc
 * comment), so a peek taken afterwards would always read `undefined`.
 */
export function peekExpiredRole(env?: AdminEnv | null): string | undefined {
  return expired.get(resolveEnv(env))?.role
}

/**
 * Another tab changed a session. If the account this tab was showing ended or
 * was replaced, its data goes with it; a token refresh changes nothing else.
 */
function onOtherTab({ key, oldValue, newValue }: StorageEvent): void {
  for (const env of ADMIN_ENVS) {
    // A `null` key means all of localStorage was cleared.
    if (key !== null && key !== sessionKey(env)) continue
    const before = signInId(parseSession(oldValue))
    if (key === null || (before !== null && before !== signInId(parseSession(newValue)))) {
      defaultSessionCaches.clearQueries(env)
    }
    // Whatever had expired here, that tab has since signed in or out.
    expired.delete(env)
    // Read again: by now this tab may have signed someone else in.
    notify(getSession(env), env)
  }
}

if (isAdminHost() && typeof window !== "undefined") window.addEventListener("storage", onOtherTab)
