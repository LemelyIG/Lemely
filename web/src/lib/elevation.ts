import type { AdminEnv } from "@/lib/adminEnv"
import { ApiError, request, type ApiInit } from "@/lib/api"
import { referenceErrorCode } from "@/lib/adminReference"
import { sessionGeneration } from "@/lib/auth/storage"

/*
 * Production writes need a fresh password (plan Task 10). The elevated token
 * that buys is kept here, in memory only: never in storage, a URL, a log or the
 * query cache. One entry per environment, bound to the sign-in that won it, so
 * a new sign-in or a sign-out drops it. Timed on both clocks, taking whichever
 * has less left: `performance.now()` so setting the wall clock back cannot
 * stretch it, `Date.now()` because `performance.now()` stands still while the
 * machine sleeps.
 */

interface Elevation {
  token: string
  until: number
  wallUntil: number
  generation: string
}

const held = new Map<AdminEnv, Elevation>()

const REFUSED = { code: "elevation_required" }

/** Asks for a fresh sign-in. Rejects with the server's refusal (403 `wrong_password`, 429, 503). */
export async function reauth(env: AdminEnv, password: string, signal?: AbortSignal): Promise<void> {
  held.delete(env)
  const generation = sessionGeneration(env)
  // Timed from before the request: the server's clock started no later than this.
  const started = performance.now()
  const startedWall = Date.now()
  const answer = await request<{ elevatedToken: string; expiresInSeconds: number }>("/auth/reauth", {
    env,
    method: "POST",
    body: JSON.stringify({ password }),
    signal,
  })
  signal?.throwIfAborted()
  // Another sign-in took over while this was out: the token is not theirs.
  if (sessionGeneration(env) !== generation) throw new ApiError(403, "Session changed", { code: "session_required" })
  const lasts = answer.expiresInSeconds * 1000
  held.set(env, { token: answer.elevatedToken, until: started + lasts, wallUntil: startedWall + lasts, generation })
}

/**
 * One password check at a time, as a form makes them. Starting another or
 * `abort()` (the dialog closing) aborts the one out, and its answer, even one
 * already on the way, stores no token.
 */
export function reauthAttempts() {
  let active: AbortController | null = null
  return {
    get busy() {
      return active !== null
    },
    abort() {
      active?.abort()
      active = null
    },
    /** True when elevated, false when superseded or aborted; a refusal of the current attempt throws. */
    async run(env: AdminEnv, password: string): Promise<boolean> {
      active?.abort()
      const request = new AbortController()
      active = request
      try {
        await reauth(env, password, request.signal)
        return active === request
      } catch (err) {
        if (active !== request) return false
        throw err
      } finally {
        if (active === request) active = null
      }
    },
  }
}

/** Milliseconds left on the clock with less left. */
function msLeft(entry: Elevation): number {
  return Math.min(entry.until - performance.now(), entry.wallUntil - Date.now())
}

function current(env: AdminEnv): Elevation | null {
  const entry = held.get(env)
  if (!entry) return null
  if (entry.generation !== sessionGeneration(env) || msLeft(entry) <= 0) {
    held.delete(env)
    return null
  }
  return entry
}

/** Whole seconds of elevation left in `env`; 0 when there is none. */
export function elevationLeft(env: AdminEnv): number {
  const entry = current(env)
  return entry ? Math.floor(msLeft(entry) / 1000) : 0
}

/** `request` with `env`'s elevated token added. Refuses without sending when `env` is not elevated. */
export async function elevatedRequest<T>(env: AdminEnv, path: string, init: ApiInit): Promise<T> {
  const entry = current(env)
  if (!entry) throw new ApiError(403, "Elevation required", REFUSED)
  // `request` spreads headers into a plain object, so a `Headers` or a pair list is flattened first.
  const headers =
    init.headers instanceof Headers || Array.isArray(init.headers)
      ? Object.fromEntries(new Headers(init.headers).entries())
      : init.headers
  try {
    return await request<T>(path, { ...init, env, headers: { ...headers, "X-Lemely-Elevated": entry.token } })
  } catch (err) {
    if (err instanceof ApiError && err.status === 403 && referenceErrorCode(err) === "elevation_required") held.delete(env)
    throw err
  }
}

/** Ends elevation in `env`, or everywhere. */
export function dropElevation(env?: AdminEnv): void {
  if (env) held.delete(env)
  else held.clear()
}
