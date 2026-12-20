import type { ActivityEvent } from "./types"
import { activeEnv, apiBase, resolveEnv, type AdminEnv } from "./adminEnv"
import { reportAccessRestricted } from "./accessRestricted"
import { endSession, getSession, markSessionExpired, sessionGeneration, setSession } from "./auth/storage"
import { isTokenExpired } from "./auth/jwt"
import { filenameFromDisposition } from "./contentDisposition"
import { parseRetryAfter } from "./routeError"
import {
  actingHeaders,
  actingLeadFor,
  looksLikeTeamLeadUnavailable,
  looksLikeTeamPermissionDenied,
  teamLeadUnavailableMessage,
  teamPermissionDeniedMessage,
  type ActingLead,
} from "./actingTeacher"

/*
 * Typed API client. Frontend-first this run: request() hits the FastAPI backend
 * (proxied at /api by Vite) and callers pass a stub fallback used when the
 * backend is unreachable, so screens render against mock data during dev.
 *
 * When the backend lands, delete the `fallback` args — the call sites stay the
 * same. SSE job streams (extract / grade / aggregate) are consumed via
 * streamActivity(), which parses the `data:` lines of an EventSourceResponse.
 */

/*
 * Admin environments (`adminEnv.ts`). Each exported transport fixes its
 * environment and the sign-in it acts for once, synchronously, before any
 * `await`, and every later step (token, refresh, replay, URL) is handed that
 * value. Reading either again part-way would let a switch send one backend's
 * token to the other, or let one account's write go out as the next account's.
 */

interface Bound {
  /** `null` off the admin host. */
  env: AdminEnv | null
  /** Constant off the admin host, where a call is never stale. */
  generation: string
}

function bind(requested?: AdminEnv): Bound {
  const env = resolveEnv(requested)
  return { env, generation: sessionGeneration(env) }
}

/** Whether the sign-in this call was made for is still the one in force. */
function isCurrent({ env, generation }: Bound): boolean {
  return generation === sessionGeneration(env)
}

/** A refusal speaks for the app only while its account and environment are the ones in use. */
function reportRefusal(bound: Bound, status: number, detail: unknown, body: unknown): void {
  if (isCurrent(bound) && bound.env === activeEnv()) reportAccessRestricted(status, detail, body)
}

/** `RequestInit` plus the admin environment to use instead of the active one. */
export type ApiInit = RequestInit & { env?: AdminEnv }

export class ApiError extends Error {
  status: number
  /**
   * The raw `detail` value from a FastAPI error body, when present —
   * structured (e.g. placement's 409, whose `detail` is a full
   * `PlacementAvailabilityDTO` object, not a string) as well as scalar. A
   * caller that needs the machine-readable shape (P4.8's "start now" retry,
   * which must render the same honest unavailable-reason panel S-03 shows
   * on load, not a generic failure) reads this instead of parsing `message`.
   * `undefined` when the body wasn't JSON or carried no `detail` key.
   */
  detail?: unknown
  /**
   * The full parsed JSON error body, when the response was JSON — additive
   * next to `detail`, never a replacement for it (Task 14 review, Critical
   * 1). `detail` stays exactly what it always was (the `detail` key alone,
   * unwrapped), because ~10 existing callers already read it as that. This
   * exists for the body shapes FastAPI returns *flat*, where a sibling key
   * beside `detail` carries the rest of the answer — the paper-deletion 409
   * hold is `{"detail": "...", "deletableFrom": "..."}` (design §8: no
   * reason, just the string and the date), not `{"detail": {...}}`. A caller
   * that only had `detail` could see the sentence but never the date it
   * refers to. `undefined` under the same conditions `detail` is: the body
   * wasn't JSON, or was empty.
   */
  body?: unknown
  /**
   * Seconds to wait before retrying, parsed from a 429 (or 503)'s
   * `Retry-After` header via `parseRetryAfter` (`lib/routeError.ts`) — the
   * live countdown `RouteErrorScreen`/`PortalErrorFallback` show for
   * `too-many-requests` comes from here. `undefined` when the response
   * carried no such header, or a fourth argument was never passed (every
   * `ApiError` constructed outside `request()`, `streamActivity()` and the
   * binary GETs, and every test in this codebase that builds one by hand).
   */
  retryAfter?: number
  /**
   * A sentence this client wrote for the reader, as opposed to `message`, which is whatever the
   * server (or the status line) said. Set only where the client knows more than the server told it:
   * today, an assistant's refusal, where the lead's name is only known here. Outcome modules read
   * this rather than `message`, which they must never render.
   */
  readerMessage?: string
  constructor(
    status: number,
    message: string,
    detail?: unknown,
    retryAfter?: number,
    body?: unknown,
  ) {
    super(message)
    this.status = status
    this.detail = detail
    this.retryAfter = retryAfter
    this.body = body
  }
}

/**
 * `ApiInit` plus the one switch the acting-teacher header needs.
 *
 * `asSelf` keeps a request out of the lead's data even while the caller is acting for one. It
 * exists for own-account screens (the team page) that read an adopted route such as
 * `/teacher/classes` for their own purposes: the header goes on by route, and a route cannot know
 * which screen asked.
 */
export interface ApiRequestInit extends ApiInit {
  asSelf?: boolean
}

/**
 * True for the server's refusal of an assistant's action: 403 `team_permission_denied`
 * (`lemely/web/deps.py`). `request()` has already put the plain sentence on `message`; an outcome
 * module that maps a 403 to its own words checks this first so it does not replace that sentence.
 */
export function isTeamPermissionDenied(err: unknown): boolean {
  return err instanceof ApiError && looksLikeTeamPermissionDenied(err)
}

/** True for the server's 403 `team_lead_unavailable` (the lead's team cannot be reached right now). */
export function isTeamLeadUnavailable(err: unknown): boolean {
  return err instanceof ApiError && looksLikeTeamLeadUnavailable(err)
}

/**
 * The refusal as a reader sees it. The server's own message ("You do not have permission to do
 * this for that teacher.") names no team; the lead's name is only known here.
 */
function refusalFor(status: number, detail: unknown, lead: ActingLead | null): string | null {
  if (status !== 403) return null
  const probe = { status, detail }
  // Only an acting request can earn these refusals; if one ever arrives without a lead in hand it
  // still gets a sentence rather than "403 ", just without a name in it.
  if (looksLikeTeamPermissionDenied(probe)) return teamPermissionDeniedMessage(lead?.leadName ?? null)
  if (looksLikeTeamLeadUnavailable(probe)) return teamLeadUnavailableMessage(lead?.leadName ?? null)
  return null
}

/** The ApiError for a failed response, with the client's own sentence attached where it has one. */
function failure(
  status: number,
  parsed: { message: string; detail?: unknown; body?: unknown },
  retryAfter: number | undefined,
  lead: ActingLead | null,
): ApiError {
  const sentence = refusalFor(status, parsed.detail, lead)
  const err = new ApiError(status, sentence ?? parsed.message, parsed.detail, retryAfter, parsed.body)
  if (sentence !== null) err.readerMessage = sentence
  return err
}

/**
 * The sentence for an assistant's refusal (either code), or `null` when `err` is not one. What an
 * outcome module returns instead of its own 403 wording.
 */
export function teamDeniedText(err: unknown): string | null {
  if (isTeamPermissionDenied(err)) return (err as ApiError).readerMessage ?? teamPermissionDeniedMessage(null)
  if (isTeamLeadUnavailable(err)) return (err as ApiError).readerMessage ?? teamLeadUnavailableMessage(null)
  return null
}

/** Build the base headers for a request: JSON content-type + the bearer token
 * it is given (never one it looks up itself, see `ApiInit` above), ahead of any caller-supplied headers so a
 * caller can still override either if it ever needs to. Skips the JSON
 * content-type for a `FormData` body — the browser must set its own
 * multipart boundary, so a caller uploading a file (e.g. `uploadScan` in
 * `lib/hooks/useStudentApi.ts`) can pass a `FormData` body straight through. */
function authHeaders(isFormData: boolean, token: string | undefined): HeadersInit {
  return {
    ...(isFormData ? {} : { "Content-Type": "application/json" }),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  }
}

/*
 * Silent refresh.
 *
 * Access tokens are short-lived by design, so hitting an expired one is the
 * normal course of events, not an error: the client redeems its refresh token
 * for a new one and replays the request. What the user should never see is the
 * server's own words about it — before this existed, an hour into a session
 * every request came back 401 "Invalid access token: Signature has expired" and
 * every screen rendered that string verbatim, with the route guard still
 * cheerfully rendering the portal because a (dead) session object was in
 * localStorage.
 */

/** Path prefix whose 401s mean "wrong credential", never "stale token". */
const AUTH_PATH = "/auth/"

/**
 * The refresh currently in flight per environment and sign-in, shared by every caller that wants one.
 *
 * Single-flight matters: on the first load after a session goes stale, a dozen
 * queries fire at once and all get 401s. Without this they would each POST
 * their own refresh, and the server would be answering a thundering herd for
 * one user opening one page.
 */
const refreshInFlight = new Map<string, Promise<string | null>>()

/** Shape of `/auth/refresh`'s reply — the same DTO every sign-in returns. */
interface RefreshedSession {
  accessToken: string
  refreshToken: string | null
  userId: string
  role: string
}

async function performRefresh(bound: Bound): Promise<string | null> {
  const { env } = bound
  const session = getSession(env)
  if (!session?.refreshToken) return null
  // Storage is shared across tabs. A delayed response may only affect the sign-in
  // it refreshed, including when the browser has signed out since. Not compared
  // by access token: another tab renewing the same sign-in is not a new one.
  const stillOurs = () => isCurrent(bound) && getSession(env)?.refreshToken === session.refreshToken
  let res: Response
  try {
    res = await fetch(`${apiBase(env)}${AUTH_PATH}refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refreshToken: session.refreshToken }),
    })
  } catch {
    return null
  }
  if (res.status === 401 && stillOurs()) {
    void endSession(undefined, env)
    markSessionExpired(session.role, env)
  }
  if (res.status === 403) {
    const parsed = parseErrorBody(res.status, res.statusText, await res.clone().text().catch(() => ""))
    if (stillOurs()) reportRefusal(bound, res.status, parsed.detail, parsed.body)
  }
  if (!res.ok) return null
  const body = (await res.json()) as RefreshedSession
  if (!stillOurs()) return null
  setSession(
    {
      accessToken: body.accessToken,
      // The backend does not rotate refresh tokens, but it does echo one back;
      // keep ours if it ever answers without one rather than losing the session.
      refreshToken: body.refreshToken ?? session.refreshToken,
      userId: body.userId,
      role: body.role,
    },
    env,
  )
  return body.accessToken
}

/**
 * Renew the bound sign-in's access token, at most once concurrently.
 *
 * Resolves to the new token, or `null` when we still don't have one, which
 * includes when that sign-in is over: its successor's token is not ours to send. If the
 * server actively refused, the session is cleared and flagged as expired here,
 * so `AuthContext` hears about it and `RequireAuth` moves the user to the
 * session-ended screen, which offers the sign-in for their role and carries
 * the page they were on, instead of leaving them inside a dead portal.
 */
async function refreshSession(bound: Bound): Promise<string | null> {
  if (!isCurrent(bound)) return null
  const key = JSON.stringify([bound.env, bound.generation])
  let inFlight = refreshInFlight.get(key)
  if (!inFlight) {
    inFlight = performRefresh(bound).finally(() => {
      refreshInFlight.delete(key)
    })
    refreshInFlight.set(key, inFlight)
  }
  const token = await inFlight
  return isCurrent(bound) ? token : null
}

/**
 * The token for a request that belongs to one student (a queued paper).
 *
 * Throws instead of returning a token unless that student is the one signed in
 * and the token is the one their session holds. Checked at the moment of
 * sending, first try and replay alike, so a paper can never ride on another
 * account's token, however the session changed in between. The 401 it throws
 * is not counted against the paper (`countsAsAttempt`).
 */
function ownedToken(bound: Bound, ownerId: string | undefined, token: string | undefined): string | undefined {
  if (ownerId) {
    const session = getSession(bound.env)
    if (!token || session?.userId !== ownerId || session.accessToken !== token) throw new ApiError(401, "Session changed")
  }
  return token
}

/**
 * The bearer token to send, renewing it first if it has already expired.
 *
 * Pre-empting the 401 keeps a page-load after a long absence from firing a
 * screenful of requests that are all certain to fail before any of them
 * recovers.
 */
async function tokenForRequest(bound: Bound): Promise<string | undefined> {
  if (!isCurrent(bound)) return undefined
  const session = getSession(bound.env)
  if (!session) return undefined
  if (session.refreshToken && isTokenExpired(session.accessToken)) {
    return (await refreshSession(bound)) ?? undefined
  }
  return session.accessToken
}

/**
 * Turn a failed response's body text into the `{message, detail}` pair
 * FastAPI's `{"detail": ...}` convention decodes to.
 *
 * Shared by `request()`, `streamActivity()` and `uploadWithProgress()` so
 * there is exactly one place that knows this shape instead of three that can
 * quietly drift apart — see `request()`'s own comment below for the full
 * story of why the `detail` handling looks the way it does. A non-empty
 * string `detail` becomes `message` verbatim; a structured `detail` (e.g.
 * placement's 409 `PlacementAvailabilityDTO`) is preserved in the return
 * value for `ApiError.detail` but left out of `message`, which falls back to
 * `${status} ${statusText}` — the same fallback a body that isn't JSON, or
 * isn't present at all, gets.
 */
/**
 * Exported (Task 14 review, Critical 1) so a caller-facing test can prove a
 * refusal renders through the REAL parsing path — the exact function
 * `request()`/`streamActivity()`/`uploadWithProgress()` all call on a
 * non-OK response — rather than a hand-built `ApiError` that could pass
 * while the real parser still dropped the field a test never exercised.
 */
export function parseErrorBody(
  status: number,
  statusText: string,
  bodyText: string,
): { message: string; detail?: unknown; body?: unknown } {
  let message = `${status} ${statusText}`
  let detail: unknown
  let body: unknown
  try {
    const parsed: unknown = JSON.parse(bodyText)
    if (parsed && typeof parsed === "object") {
      // Kept separate from `detail` below (Task 14 review, Critical 1):
      // this is the WHOLE body, unwrapped, for a caller that needs a
      // sibling key FastAPI sent flat next to `detail` — `detail` itself is
      // unchanged, still exactly the `detail` key's own value.
      body = parsed
    }
    if (parsed && typeof parsed === "object" && "detail" in parsed) {
      detail = (parsed as { detail: unknown }).detail
      if (typeof detail === "string" && detail.length > 0) {
        message = detail
      }
    }
  } catch {
    // Body wasn't JSON (or empty) — keep the generic status text.
  }
  return { message, detail, body }
}

export async function request<T>(
  path: string,
  { env: requestedEnv, asSelf, ...init }: ApiRequestInit = {},
  fallback?: T,
): Promise<T> {
  const bound = bind(requestedEnv)
  const { env } = bound
  // Decided once, up front: a request replayed after a silent refresh must go out as the same
  // person, and a switch made while it is in flight must not change who it was sent for.
  const lead = actingLeadFor(path, asSelf)
  try {
    // `/auth/reauth` is made by a signed-in admin, so it is an ordinary call: a
    // stale bearer is refreshed and replayed once, like any other request.
    const isAuthCall = path.startsWith(AUTH_PATH) && path !== "/auth/reauth"
    // `...init` FIRST, then headers. The other order — which this had — meant a
    // caller that passed any `headers` of its own replaced the merged object
    // wholesale, silently dropping the `Authorization` header with it. The three
    // `useNotificationPrefsApi` calls that set a `Content-Type` were going out
    // with no bearer token at all as a result.
    const send = (token: string | undefined): Promise<Response> =>
      fetch(`${apiBase(env)}${path}`, {
        ...init,
        headers: {
          ...authHeaders(init.body instanceof FormData, token),
          ...actingHeaders(lead),
          ...init.headers,
        },
      })

    let res = await send(isAuthCall ? getSession(env)?.accessToken : await tokenForRequest(bound))
    if (res.status === 401 && !isAuthCall) {
      // Not necessarily a stale token — a device signed out from another
      // browser lands here too — but the recovery is identical: ask for a new
      // one, and if the server won't give us one, the session is over. Replayed
      // at most once, so a 401 that refreshing cannot fix (an unrecognised role,
      // say) surfaces as itself instead of looping.
      //
      // Safe to replay because every body this client sends is a JSON string or
      // a FormData, both of which fetch can read twice. A streaming body would
      // not be, and would need buffering here first.
      const renewed = await refreshSession(bound)
      if (renewed) res = await send(renewed)
    }
    if (!res.ok) {
      // FastAPI's default exception handler responds `{"detail": "..."}` for
      // every `HTTPException` this backend raises — a 422's "Reason X is not
      // currently firing for this student" (T-06 acknowledge) or a 403's
      // real tenancy message, for example. This was previously discarded
      // entirely in favour of the generic `"422 Unprocessable Entity"`
      // status text, which every screen's `error.message` render (Overview,
      // Classes, ClassRoster, MarkSchemes, ...) then surfaced verbatim —
      // real backend detail thrown away, not just here. Falls back to the
      // status text when the body isn't JSON or carries no `detail` string
      // (e.g. a 204, or a non-FastAPI failure upstream).
      const parsed = parseErrorBody(res.status, res.statusText, await res.clone().text().catch(() => ""))
      // `Retry-After` matters here specifically because this is the one path
      // a 429 or a 503 from every ordinary API call comes through — see the
      // field's own doc on `ApiError` above.
      const retryAfter = parseRetryAfter(res.headers.get("Retry-After"), new Date())
      // The sign-in/sign-up forms show this refusal inline; only other calls are a cut-off.
      // (Refresh is reported from `performRefresh`, which has its own check.)
      if (!isAuthCall) reportRefusal(bound, res.status, parsed.detail, parsed.body)
      throw failure(res.status, parsed, retryAfter ?? undefined, lead)
    }
    // A 204 (e.g. `DELETE /classes/{id}`) has no body — `res.json()` would
    // throw on the empty string. `T` is `void` at every such call site.
    if (res.status === 204) return undefined as T
    return (await res.json()) as T
  } catch (err) {
    if (fallback !== undefined) return fallback
    throw err instanceof ApiError ? err : new ApiError(0, String(err))
  }
}

/** An object URL for a fetched file, and the name the server proposed for it, if it proposed one. */
export interface BlobDownload {
  url: string
  filename: string | null
}

/**
 * The request, silent refresh and refusal handling shared by every binary GET below
 * (`fetchBlobDownload`, `fetchBlobUrl`, `fetchBlob`): the successful Response, whose body the
 * caller reads. One place, so no export can drift from the others on a refresh or a refusal.
 */
async function fetchBlobResponse(
  path: string,
  { env: requestedEnv, asSelf, ...init }: ApiRequestInit = {},
): Promise<Response> {
  const bound = bind(requestedEnv)
  const { env } = bound
  // A paper's scan and a review crop are adopted routes: for an assistant they must come from
  // the lead's papers, like every other read on the screen they sit in.
  const lead = actingLeadFor(path, asSelf)
  const send = (token: string | undefined): Promise<Response> =>
    fetch(`${apiBase(env)}${path}`, {
      ...init,
      headers: { ...authHeaders(false, token), ...actingHeaders(lead), ...init.headers },
    })

  let res = await send(await tokenForRequest(bound))
  if (res.status === 401) {
    const renewed = await refreshSession(bound)
    if (renewed) res = await send(renewed)
  }
  if (!res.ok) {
    const parsed = parseErrorBody(res.status, res.statusText, await res.clone().text().catch(() => ""))
    // A busy 503's `Retry-After` is carried as `request()` carries it, so a caller that retries
    // (`useScanPreview`, #293) waits as long as the server asked.
    const retryAfter = parseRetryAfter(res.headers.get("Retry-After"), new Date())
    reportRefusal(bound, res.status, parsed.detail, parsed.body)
    throw failure(res.status, parsed, retryAfter ?? undefined, lead)
  }
  return res
}

/**
 * GET a binary endpoint with the bearer token and return an object URL for it.
 *
 * Exists because `<img src>` / `<embed src>` cannot send an `Authorization`
 * header, so any image behind an authenticated route (e.g. a paper's scan
 * thumbnail, `GET /papers/{id}/preview`) has to be fetched by hand and handed to
 * the element as a blob. Putting the token in the query string instead would
 * write a credential into every proxy access log.
 *
 * The caller owns the returned URL and must `URL.revokeObjectURL` it — see
 * `useScanPreview` in `lib/hooks/useTeacherApi.ts` for the ownership pattern.
 *
 * Carries the same silent-refresh handling as `request()` — pre-emptive renewal
 * plus one replay on a 401. An image left out of that would be the one thing on
 * the screen still showing a stale-session failure after every other panel had
 * quietly recovered.
 */
export async function fetchBlobDownload(path: string, init: ApiRequestInit = {}): Promise<BlobDownload> {
  const res = await fetchBlobResponse(path, init)
  const filename = filenameFromDisposition(res.headers.get("Content-Disposition"))
  return { url: URL.createObjectURL(await res.blob()), filename }
}

/** `fetchBlobDownload` for a caller that needs only the URL. */
export async function fetchBlobUrl(path: string, init: ApiRequestInit = {}): Promise<string> {
  return (await fetchBlobDownload(path, init)).url
}

/**
 * The authenticated response body as a Blob, with `fetchBlobUrl`'s refresh and
 * refusal handling. For code that wants the bytes themselves: fetching a
 * `blob:` URL back is refused by the CSP (`connect-src` does not list `blob:`).
 */
export async function fetchBlob(path: string, init: ApiRequestInit = {}): Promise<Blob> {
  return (await fetchBlobResponse(path, init)).blob()
}

/**
 * Consume an SSE job stream (POST + bearer works via fetch; native EventSource
 * cannot). Yields each parsed `data:` payload until a terminal [DONE] sentinel.
 *
 * A plain function around the generator: a generator body does not run until
 * the first `next()`, so the call is bound here, when it is made.
 */
export function streamActivity(
  path: string,
  { env, asSelf, ...init }: ApiRequestInit = {},
  ownerId?: string,
): AsyncGenerator<ActivityEvent> {
  // The lead is read here, with the environment: a generator's body only starts on `next()`.
  return streamFrom(bind(env), path, init, actingLeadFor(path, asSelf), ownerId)
}

async function* streamFrom(
  bound: Bound,
  path: string,
  init: RequestInit,
  lead: ActingLead | null,
  ownerId?: string,
): AsyncGenerator<ActivityEvent> {
  const { env } = bound
  // Same ordering fix as `request()`: `...init` first so a caller's headers
  // merge with the auth header instead of replacing it.
  const open = (token: string | undefined): Promise<Response> =>
    fetch(`${apiBase(env)}${path}`, {
      method: "POST",
      ...init,
      headers: {
        ...authHeaders(false, ownedToken(bound, ownerId, token)),
        ...actingHeaders(lead),
        ...init.headers,
      },
    })

  // Job streams are the longest-running thing the app does, so they are the
  // most likely to be started on a token that has just gone stale — and a
  // failure here is silent (no body, generator ends, the screen just never
  // shows progress). Same recovery as `request()`.
  let res = await open(await tokenForRequest(bound))
  if (res.status === 401) {
    if (ownerId && getSession(env)?.userId !== ownerId) throw new ApiError(401, "Session changed")
    const renewed = await refreshSession(bound)
    if (renewed) res = await open(renewed)
  }
  /*
   * A non-OK response is a failure, not an empty stream (P4.2).
   *
   * This check did not exist, and its absence was silent by construction: a
   * 500 or a 503 from FastAPI carries a JSON body, so `res.body` was truthy,
   * the reader found no `data:` lines in it, the generator ended, and the
   * caller's `for await` loop simply finished. On `CorrectPaper` that meant a
   * student pressed "Mark this paper", watched the panel sit there, and got
   * back "Ready when you are" with no error, no result, and no way to tell
   * that anything had gone wrong at all.
   *
   * `request()` and `fetchBlobUrl()` above both throw here; this was the one
   * transport of the three that did not, which is why it is written the same
   * way as `request()`'s branch rather than more cheaply — a caller that reads
   * `ApiError.detail` must get the same shape from all three.
   */
  if (!res.ok) {
    const parsed = parseErrorBody(res.status, res.statusText, await res.clone().text().catch(() => ""))
    const retryAfter = parseRetryAfter(res.headers.get("Retry-After"), new Date())
    reportRefusal(bound, res.status, parsed.detail, parsed.body)
    throw failure(res.status, parsed, retryAfter ?? undefined, lead)
  }
  if (!res.body) return
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ""
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    const frames = buf.split("\n\n")
    buf = frames.pop() ?? ""
    for (const frame of frames) {
      const line = frame.split("\n").find((l) => l.startsWith("data:"))
      if (!line) continue
      const data = line.slice(5).trim()
      if (data === "[DONE]") return
      try {
        yield JSON.parse(data) as ActivityEvent
      } catch {
        yield { type: "log", message: data }
      }
    }
  }
}

/**
 * Bytes moved so far and, when the browser can tell us, the total.
 *
 * `total` is `undefined` — never a guess — when the upload is not
 * length-computable (`ProgressEvent.lengthComputable === false`, which
 * happens for a chunked or otherwise size-unknown transfer). A caller that
 * wants a percentage divides `loaded / total` itself and has to handle that
 * `undefined` case; inventing a fake total here would let it render a bar
 * that lies.
 */
export interface UploadProgress {
  loaded: number
  total: number | undefined
}

/** What `sendXhr` resolves to: shaped like the pieces of a `fetch` `Response`
 * that `parseErrorBody`/`JSON.parse` and the success path below actually
 * need, so both can be written once and shared with `request()`. */
interface XhrOutcome {
  status: number
  statusText: string
  text: string
  getHeader: (name: string) => string | null
}

/**
 * One XHR round trip for `uploadWithProgress`, wrapped in a promise.
 *
 * Not `request()`'s `fetch`-based `send` helper, because none of this exists
 * on `fetch`: `xhr.upload.onprogress` is the entire reason this transport is
 * XHR at all (see the module this is called from). Everything else here is
 * XHR's more awkward way of getting the same things `fetch` gives `request()`
 * for free — a settled promise, response text, and header lookup — so the
 * caller (`uploadWithProgress`) can build the same `ApiError` shape from
 * either transport.
 */
function sendXhr(
  env: AdminEnv | null,
  path: string,
  form: FormData,
  token: string | undefined,
  onProgress: ((progress: UploadProgress) => void) | undefined,
  signal: AbortSignal | undefined,
  extraHeaders: Record<string, string> | undefined,
): Promise<XhrOutcome> {
  return new Promise((resolve, reject) => {
    // Handle a signal that arrived pre-aborted (the caller cancelled before
    // this ever got to run) without opening a connection at all.
    if (signal?.aborted) {
      reject(new DOMException("Upload cancelled", "AbortError"))
      return
    }

    const xhr = new XMLHttpRequest()
    xhr.open("POST", `${apiBase(env)}${path}`)
    // FormData body, so no `Content-Type` here — `authHeaders`'s `isFormData`
    // branch omits it and the browser sets its own multipart boundary. See
    // that function's doc comment; the rule is the same one `request()`
    // follows for a `FormData` body, just applied through `setRequestHeader`
    // instead of a fetch `headers` object.
    const headers = { ...authHeaders(true, token), ...extraHeaders } as Record<string, string>
    for (const [key, value] of Object.entries(headers)) {
      xhr.setRequestHeader(key, value)
    }

    const onAbort = (): void => xhr.abort()
    signal?.addEventListener("abort", onAbort)
    const cleanup = (): void => signal?.removeEventListener("abort", onAbort)

    xhr.upload.onprogress = (event) => {
      onProgress?.({
        loaded: event.loaded,
        total: event.lengthComputable ? event.total : undefined,
      })
    }
    // `upload.onprogress` is not guaranteed to deliver one last event at
    // exactly 100% — a browser can coalesce the tail of the transfer into the
    // response phase instead of reporting it as progress. Firing a final
    // progress callback here explicitly means the bar always reaches full
    // once the browser itself says the upload is done, rather than
    // occasionally sitting a few points short while FastAPI is already
    // writing the reply.
    xhr.upload.onload = (event) => {
      onProgress?.({
        loaded: event.loaded,
        total: event.lengthComputable ? event.total : undefined,
      })
    }

    xhr.onload = () => {
      cleanup()
      resolve({
        status: xhr.status,
        statusText: xhr.statusText,
        text: xhr.responseText,
        getHeader: (name) => xhr.getResponseHeader(name),
      })
    }
    xhr.onerror = () => {
      cleanup()
      // Mirrors the shape a dropped `fetch` produces downstream: `request()`'s
      // outer `catch` wraps a non-`ApiError` rejection as
      // `ApiError(0, String(err))`, and status 0 is this codebase's spelling
      // of "no response reached the server at all" —
      // `describeQueryFailure`/`studentLoadFailureMessage` (and
      // `classifyRouteError`) all key off exactly that status, so a dropped
      // upload must not read as a worse or different failure than any other
      // dropped request in the app.
      reject(new ApiError(0, "Failed to fetch"))
    }
    xhr.onabort = () => {
      cleanup()
      reject(new DOMException("Upload cancelled", "AbortError"))
    }

    // `send()` can throw synchronously (a malformed URL, a blocked scheme).
    // The `Promise` constructor turns that into a rejection on its own, but
    // it would leave the abort listener attached to the caller's signal and
    // the `xhr` alive with it, so the cleanup has to be explicit here.
    try {
      xhr.send(form)
    } catch (err) {
      cleanup()
      reject(err)
    }
  })
}

/**
 * POST multipart `FormData` via `XMLHttpRequest`, reporting upload progress
 * through `onProgress` as it goes. Everything else about this call is meant
 * to be indistinguishable from `request()` — same base URL, same auth
 * header, same pre-emptive refresh, same one-shot 401 replay, same `detail`
 * extraction, same `Retry-After` handling, same network-failure shape — see
 * `sendXhr` above for the parts XHR does differently to get there. The one
 * thing `request()` cannot offer at all is `onProgress`: `fetch` has no way
 * to report bytes sent for a request body, so `CorrectPaper.tsx`'s paper
 * upload — often several megabytes over a slow connection — used to sit
 * with nothing on screen moving until the whole thing landed.
 *
 * `headers` (Task 10, B6b): `authHeaders` still owns `Content-Type`/
 * `Authorization`, so this is additive, not a replacement — the one caller
 * today is `uploadScan`'s `idempotencyKey`, which becomes the
 * `Idempotency-Key` header the offline queue's replay (page or worker) sends
 * on every attempt of the same entry, matching `request()`'s own
 * `...init, headers: {...authHeaders(...), ...init?.headers}` ordering so an
 * XHR-based upload can override an auth header the same way a `fetch`-based
 * `request()` call already could.
 */
export async function uploadWithProgress<T>(
  path: string,
  form: FormData,
  options?: {
    onProgress?: (progress: UploadProgress) => void
    signal?: AbortSignal
    ownerId?: string
    headers?: Record<string, string>
    /** See `ApiRequestInit.asSelf`. */
    asSelf?: boolean
    env?: AdminEnv
  },
): Promise<T> {
  const { onProgress, signal, headers: callerHeaders, asSelf } = options ?? {}
  const bound = bind(options?.env)
  const lead = actingLeadFor(path, asSelf)
  const headers = { ...actingHeaders(lead), ...callerHeaders }

  try {
    return await uploadOnce<T>(bound, path, form, onProgress, signal, headers, lead, options?.ownerId)
  } catch (err) {
    // The same normalisation `request()` does at its own catch, and for the
    // same reason: without it a 2xx whose body is not JSON — a captive portal
    // or a misconfigured proxy answering `200 text/html` — throws a bare
    // `SyntaxError`, which `correctionFailureMessage` falls through to its
    // "any Error with a message" branch and prints verbatim. The student is
    // then shown `Unexpected token '<', "<!DOCTYPE "... is not valid JSON`
    // in the marking panel, which is exactly the engine wording
    // `correctionOutcome.ts`'s own header exists to keep off this screen.
    // An unguarded `res.json()` inside `refreshSession` reaches here the same
    // way.
    //
    // `AbortError` is deliberately let through as itself: a cancel is not a
    // failure, and a caller needs to tell the two apart.
    if (err instanceof ApiError) throw err
    if (err instanceof DOMException && err.name === "AbortError") throw err
    throw new ApiError(0, String(err))
  }
}

/** One `uploadWithProgress` attempt, unwrapped — see its caller for why the
 * normalisation lives one frame out. */
async function uploadOnce<T>(
  bound: Bound,
  path: string,
  form: FormData,
  onProgress: ((progress: UploadProgress) => void) | undefined,
  signal: AbortSignal | undefined,
  headers: Record<string, string> | undefined,
  lead: ActingLead | null,
  ownerId?: string,
): Promise<T> {
  const { env } = bound
  let result = await sendXhr(
    env,
    path,
    form,
    ownedToken(bound, ownerId, await tokenForRequest(bound)),
    onProgress,
    signal,
    headers,
  )
  if (result.status === 401) {
    // Same replay-once rule as `request()` (see its own comment): safe here
    // because a `FormData` body is fully buffered by the browser before
    // `xhr.send()` even starts uploading it, so sending it a second time on a
    // renewed token reads it from the same buffer rather than needing the
    // original `File`s to still be around.
    if (ownerId && getSession(env)?.userId !== ownerId) throw new ApiError(401, "Session changed")
    const renewed = await refreshSession(bound)
    if (renewed) result = await sendXhr(env, path, form, ownedToken(bound, ownerId, renewed), onProgress, signal, headers)
  }
  if (result.status < 200 || result.status >= 300) {
    const parsed = parseErrorBody(result.status, result.statusText, result.text)
    const retryAfter = parseRetryAfter(result.getHeader("Retry-After"), new Date())
    reportRefusal(bound, result.status, parsed.detail, parsed.body)
    throw failure(result.status, parsed, retryAfter ?? undefined, lead)
  }
  // Same 204 special-case as `request()` — `JSON.parse("")` would throw.
  if (result.status === 204) return undefined as T
  return JSON.parse(result.text) as T
}
