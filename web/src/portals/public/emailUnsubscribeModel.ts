/*
 * The logic behind `/email/unsubscribe?token=…` (lane L11), apart from the screen: reading the
 * token, the one request, and what each answer means. Pure and fetch-injectable so the tests need
 * no DOM.
 *
 * The call is a plain `fetch`, not `request` from `@/lib/api`: the reader of an email may be signed
 * out, and that helper attaches a bearer token and can end a session. Nothing is sent until the
 * reader presses the button, so a mail scanner that opens the link changes nothing.
 */

export const UNSUBSCRIBE_PATH = '/api/email/unsubscribe'

export type UnsubscribeState =
  | 'confirm' // a token is present: ask first
  | 'working' // the button was pressed
  | 'done'
  | 'invalid' // no token, or the server refused it
  | 'rate' // too many tries
  | 'failed' // network or server trouble: retry

/** The request body for a token. Returned unchanged: the server owns every judgement about it. */
export function unsubscribeBody(token: string): { token: string } {
  return { token }
}

/** Whether there is a token worth asking about. Blank is the same as missing. */
export function hasToken(token: string): boolean {
  return token.trim().length > 0
}

/** The `token` query parameter of a search string, trimmed, or `''`. */
export function readToken(search: string): string {
  return new URLSearchParams(search).get('token')?.trim() ?? ''
}

/** The state a response status leaves the page in. 204 is the only success. */
export function stateForStatus(status: number): UnsubscribeState {
  if (status === 204) return 'done'
  if (status === 400) return 'invalid'
  if (status === 429) return 'rate'
  return 'failed'
}

/**
 * Sends the one request. A thrown fetch (offline, DNS) is `failed`, never an exception: the page
 * always has a state to show and a retry to offer.
 */
export async function submitUnsubscribe(
  token: string,
  fetchImpl: typeof fetch = fetch,
): Promise<Exclude<UnsubscribeState, 'confirm' | 'working'>> {
  if (!hasToken(token)) return 'invalid'
  let response: Response
  try {
    response = await fetchImpl(UNSUBSCRIBE_PATH, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(unsubscribeBody(token)),
    })
  } catch {
    return 'failed'
  }
  const next = stateForStatus(response.status)
  return next === 'confirm' || next === 'working' ? 'failed' : next
}

/**
 * Whether the heading takes focus after this state. A press disables the button and then swaps it
 * for a link or a retry, so focus would fall to the page; the heading is where the answer is read.
 * Never on arrival (the skip link stays first) and never while the request is out.
 */
export function focusesHeading(state: UnsubscribeState, pressed: boolean): boolean {
  return pressed && state !== 'confirm' && state !== 'working'
}

export interface UnsubscribeCopy {
  title: string
  body: string
}

/** What each state says. Short, kind, and never a technical word. */
export const UNSUBSCRIBE_COPY: Record<UnsubscribeState, UnsubscribeCopy> = {
  confirm: {
    title: 'Turn off these emails?',
    body: 'We will stop sending this kind of email. You can turn it back on any time in Emails.',
  },
  working: { title: 'Turning off', body: 'One moment.' },
  done: { title: 'Done', body: 'You can turn them back on in Emails.' },
  invalid: {
    title: 'This link does not work',
    body: 'It may be old or cut short. You can change your emails any time in Emails.',
  },
  rate: { title: 'Too many tries', body: 'Wait a minute, then try again.' },
  failed: { title: 'That did not go through', body: 'Check your connection, then try again.' },
}
