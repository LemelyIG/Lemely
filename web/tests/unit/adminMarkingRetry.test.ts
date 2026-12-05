import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement as h } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { EnvPill } from "@/components/ui/env-pill"
import { ApiError } from "@/lib/api"
import { isRetryRefusal, retryMarkingFailureMessage } from "@/lib/adminOutcome"
import type { MarkingAttentionItem } from "@/lib/adminTypes"
import { platformNavItems, resolveAdminTrail } from "@/portals/admin/data"
import { AttentionList, RetryConfirmDialog } from "@/portals/admin/screens/MarkingRetries"
import { stripComments } from "./support/jsxSource"

vi.mock("@/components/ui/modal", () => ({
  Modal: (props: {
    open: boolean
    title: unknown
    description?: unknown
    children: unknown
    footer?: unknown
    env?: string
  }) =>
    props.open
      ? h(
          "div",
          { role: "dialog", "data-env": props.env ?? "console" },
          h("h2", null, props.title as never),
          h("p", null, props.description as never),
          props.children as never,
          props.footer as never,
        )
      : null,
}))
vi.mock("@/lib/useNativeFrame", () => ({ useNativeFrame: () => ({ native: false, platform: "web" }) }))

const WEB = join(import.meta.dirname, "..", "..")

function item(overrides: Partial<MarkingAttentionItem> = {}): MarkingAttentionItem {
  return {
    submissionId: "00000000-0000-4000-8000-000000000001",
    studentName: "Test Student",
    quizTitle: "Practice quiz A",
    submittedAt: "2026-12-01T09:30:00Z",
    lastAttemptAt: "2026-12-01T09:31:00Z",
    problem: "Marking stopped with an error. No marks were saved.",
    state: "needs_retry",
    ...overrides,
  }
}

const noop = () => {}

function list(items: MarkingAttentionItem[], queued: string[] = []): string {
  return renderToStaticMarkup(h(AttentionList, { items, queued: new Set(queued), onRetry: noop }))
}

/** The Retry button's opening tag, so `disabled` is read off that button and nothing else. */
function retryButton(html: string): string {
  const match = html.match(/<button[^>]*>(?:(?!<\/button>).)*Retry marking(?:(?!<\/button>).)*<\/button>/s)
  expect(match, "a Retry marking button").not.toBeNull()
  return match![0].slice(0, match![0].indexOf(">") + 1)
}

describe("the marking attention list", () => {
  it("shows the student, the quiz, the plain problem and both times", () => {
    const html = list([item()])
    expect(html).toContain("Test Student")
    expect(html).toContain("Practice quiz A")
    expect(html).toContain("Marking stopped with an error. No marks were saved.")
    expect(html).toContain('dateTime="2026-12-01T09:30:00Z"')
    expect(html).toContain('dateTime="2026-12-01T09:31:00Z"')
  })

  it("says when marking was never attempted rather than printing an empty time", () => {
    const html = list([item({ lastAttemptAt: null, problem: "Marking never started." })])
    expect(html).toContain("Not tried yet")
  })

  it("offers an enabled Retry on a row that needs one", () => {
    expect(retryButton(list([item()]))).not.toMatch(/\sdisabled(?:=""|\s|>)/)
  })

  it("turns Retry off and says so while a retry is running", () => {
    const html = list([item({ state: "marking" })])
    expect(retryButton(html)).toMatch(/\sdisabled(?:=""|\s|>)/)
    expect(html).toContain("Marking now")
  })

  it("turns Retry off and says queued straight after a retry is accepted", () => {
    const html = list([item()], [item().submissionId])
    expect(retryButton(html)).toMatch(/\sdisabled(?:=""|\s|>)/)
    expect(html).toContain("Queued")
  })
})

describe("the retry confirmation", () => {
  const render = (props: Partial<Parameters<typeof RetryConfirmDialog>[0]> = {}) =>
    renderToStaticMarkup(
      h(RetryConfirmDialog, {
        item: item(),
        pending: false,
        error: null,
        refusal: null,
        onConfirm: noop,
        onCancel: noop,
        ...props,
      }),
    )

  it("names the student and quiz and says it uses one paid marking run", () => {
    const html = render()
    expect(html).toContain('role="dialog"')
    expect(html).toContain("Test Student")
    expect(html).toContain("Practice quiz A")
    expect(html).toContain("one paid marking run")
  })

  const buttons = (html: string) => [...html.matchAll(/<button[^>]*>(.*?)<\/button>/gs)].map((m) => m[1])

  it("offers Retry marking until it is refused", () => {
    expect(buttons(render()).some((label) => label.includes("Retry marking"))).toBe(true)
  })

  it.each(["This quiz is already marked.", "Marking is already running for this quiz.", "This quiz has not been submitted yet."])(
    "after a refusal (%s) shows the plain reason and only Close",
    (reason) => {
      const html = render({ refusal: reason })
      expect(html).toContain(reason)
      expect(buttons(html)).toEqual(["Close"])
    },
  )

  it("keeps Retry marking after a failure that is not a refusal, so it can be tried again", () => {
    const html = render({
      error: "We couldn't confirm the retry started. Check this list again in a minute before trying again.",
    })
    expect(html).toContain("Check this list again in a minute")
    expect(buttons(html).some((label) => label.includes("Retry marking"))).toBe(true)
  })

  it("names the backend it was opened for, in the question and in a refusal", () => {
    expect(render({ env: "production" })).toContain('data-env="production"')
    expect(render({ env: "production", refusal: "This quiz is already marked." })).toContain('data-env="production"')
    expect(render({ env: "staging" })).toContain('data-env="staging"')
  })

  it("is a themed dialog, never a native one", () => {
    const source = stripComments(readFileSync(join(WEB, "src/portals/admin/screens/MarkingRetries.tsx"), "utf8"))
    expect(source).not.toMatch(/<dialog|<select|window\.confirm|\bconfirm\(/)
    expect(source).toMatch(/ConfirmModal/)
    const raw = readFileSync(join(WEB, "src/portals/admin/screens/MarkingRetries.tsx"), "utf8")
    expect(raw.split("\n")[0]).toMatch(/^\/\* Hallmark · pre-emit critique:/)
    expect(source).not.toMatch(/\b(?:error|err)\.message\b/)
  })
})

describe("retry refusal wording", () => {
  it("shows the API's plain 409 sentence as it is", () => {
    expect(retryMarkingFailureMessage(new ApiError(409, "conflict", "Marking is already running for this quiz."))).toBe(
      "Marking is already running for this quiz.",
    )
  })

  it("treats only a 409 as a refusal", () => {
    expect(isRetryRefusal(new ApiError(409, "conflict", "This quiz is already marked."))).toBe(true)
    expect(isRetryRefusal(new ApiError(503, "unavailable"))).toBe(false)
    expect(isRetryRefusal(new ApiError(404, "not found"))).toBe(false)
    expect(isRetryRefusal(new Error("offline"))).toBe(false)
  })

  it("words a 404 and a bare 503 for a reader", () => {
    expect(retryMarkingFailureMessage(new ApiError(404, "not found", "Quiz submission not found."))).toBe(
      "That quiz is no longer listed. Nothing has changed.",
    )
    // The queue may have created the run before failing to answer, so a bare 503 never says
    // "nothing was charged" or invites an immediate second press.
    const bare = retryMarkingFailureMessage(new ApiError(503, "unavailable"))
    expect(bare).toBe("We couldn't confirm the retry started. Check this list again in a minute before trying again.")
    expect(bare).not.toMatch(/Nothing was charged|Try again\.$/)
  })

  it("never calls a lost reply or a server fault safe to retry", () => {
    // No answer, or a 5xx, cannot prove the paid run was not queued.
    const unsure = "We couldn't confirm the retry started. Check this list again in a minute before trying again."
    for (const err of [
      new ApiError(0, "network"),
      new ApiError(500, "server error"),
      new ApiError(502, "bad gateway"),
      new Error("offline"),
    ]) {
      const message = retryMarkingFailureMessage(err)
      expect(message).toBe(unsure)
      expect(message).not.toMatch(/safe|Check your connection and try again/)
    }
    // A request the server turned away was not queued, so the usual words stay.
    expect(retryMarkingFailureMessage(new ApiError(403, "forbidden"))).toBe(
      "You don't have access to that. Check which school you're in.",
    )
  })
})

describe("the marking screen's place in the console", () => {
  it("is in the platform navigation and trails back to the console", () => {
    expect(platformNavItems.map((entry) => entry.to)).toContain("/platform/marking")
    expect(resolveAdminTrail("/platform/marking", "platform")).toEqual([
      { label: "Console", to: "/platform" },
      { label: "Marking" },
    ])
  })
})

describe("the environment pill", () => {
  it("names a bound backend even when the console has none, and stays empty otherwise", () => {
    expect(renderToStaticMarkup(h(EnvPill, {}))).toBe("")
    expect(renderToStaticMarkup(h(EnvPill, { env: "production" }))).toContain(">Production<")
  })
})
