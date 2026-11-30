import { describe, expect, it, vi } from "vitest"
import {
  UNSUBSCRIBE_COPY,
  UNSUBSCRIBE_PATH,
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

  it("has short public copy in every state: no dashes, no exclamation, no technical words", () => {
    for (const copy of Object.values(UNSUBSCRIBE_COPY)) {
      const text = `${copy.title} ${copy.body}`
      expect(text).not.toMatch(/[—!]/)
      expect(text).not.toMatch(/token|error|api|server|http/i)
    }
  })
})
