import { describe, expect, it, vi } from "vitest"
import {
  UNSUBSCRIBE_COPY,
  UNSUBSCRIBE_PATH,
  focusesHeading,
  hasToken,
  readToken,
  stateForStatus,
  submitUnsubscribe,
  unsubscribeBody,
} from "@/portals/public/emailUnsubscribeModel"

const reply = (status: number) => vi.fn(async () => new Response(null, { status })) as unknown as typeof fetch

describe("email unsubscribe model", () => {
  it("sends the token unchanged", () => {
    expect(unsubscribeBody("abc.def")).toEqual({ token: "abc.def" })
  })

  it("treats a blank token as no token", () => {
    expect(hasToken("")).toBe(false)
    expect(hasToken("   ")).toBe(false)
    expect(hasToken("abc")).toBe(true)
  })

  it("reads and trims the token from the query string", () => {
    expect(readToken("?token=%20abc.def%20")).toBe("abc.def")
    expect(readToken("?other=1")).toBe("")
    expect(readToken("")).toBe("")
  })

  it("maps statuses: only 204 is done", () => {
    expect(stateForStatus(204)).toBe("done")
    expect(stateForStatus(400)).toBe("invalid")
    expect(stateForStatus(429)).toBe("rate")
    expect(stateForStatus(200)).toBe("failed")
    expect(stateForStatus(500)).toBe("failed")
  })

  it("does not call the server without a token", async () => {
    const fetchImpl = reply(204)
    expect(await submitUnsubscribe("  ", fetchImpl)).toBe("invalid")
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it("POSTs the token as JSON to the unsubscribe path", async () => {
    const fetchImpl = reply(204)
    expect(await submitUnsubscribe("tok", fetchImpl)).toBe("done")
    const [url, init] = (fetchImpl as unknown as ReturnType<typeof vi.fn>).mock.calls[0] as [string, RequestInit]
    expect(url).toBe(UNSUBSCRIBE_PATH)
    expect(init.method).toBe("POST")
    expect(JSON.parse(String(init.body))).toEqual({ token: "tok" })
  })

  it("turns a network error into a retryable failure", async () => {
    const fetchImpl = vi.fn(async () => {
      throw new TypeError("offline")
    }) as unknown as typeof fetch
    expect(await submitUnsubscribe("tok", fetchImpl)).toBe("failed")
  })

  it("moves focus to the heading once a press has an answer, never on arrival or while working", () => {
    expect(focusesHeading("invalid", false)).toBe(false) // arriving on a bad link: the skip link stays first
    expect(focusesHeading("confirm", false)).toBe(false)
    expect(focusesHeading("working", true)).toBe(false) // the button is disabled; the answer is not in yet
    for (const answer of ["done", "invalid", "rate", "failed"] as const) {
      expect(focusesHeading(answer, true)).toBe(true)
    }
  })

  it("has short public copy in every state: no dashes, no exclamation, no technical words", () => {
    for (const copy of Object.values(UNSUBSCRIBE_COPY)) {
      const text = `${copy.title} ${copy.body}`
      expect(text).not.toMatch(/[—!]/)
      expect(text).not.toMatch(/token|error|api|server|http/i)
    }
  })
})
