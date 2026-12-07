import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import { OfflineBanner } from "@/portals/student/screens/practice/run/RunStates"

const state = vi.hoisted(() => ({ query: {} as Record<string, unknown> }))
vi.mock("react-router-dom", () => ({
  useNavigate: () => vi.fn(),
  useLocation: () => ({ key: "default" }),
  useParams: () => ({ assignmentId: "set-1" }),
  Navigate: () => null,
}))
vi.mock("@/lib/hooks/usePracticeRunApi", () => ({ usePracticeRun: () => state.query }))
vi.mock("@/lib/hooks/useReferenceApi", () => ({ useSubjectName: () => "Biology" }))
vi.mock("@/portals/student/screens/practice/run/PracticeStart", () => ({ PracticeStart: () => createElement("p", null, "Cached practice") }))
vi.mock("@/portals/student/screens/practice/run/PracticeRun", () => ({ PracticeRun: () => createElement("p", null, "Cached practice") }))

import { PracticeSet } from "@/portals/student/screens/practice/PracticeSet"

function renderFailure(status: number, data?: unknown) {
  state.query = { status: "error", isError: true, data, error: new ApiError(status, "failure"), refetch: vi.fn(), fetchStatus: "idle" }
  return renderToStaticMarkup(createElement(PracticeSet))
}

describe("OfflineBanner", () => {
  it("uses the paired theme tokens for readable text", () => {
    const html = renderToStaticMarkup(createElement(OfflineBanner))
    expect(html).toContain("bg-tertiary-container")
    expect(html).toContain("text-on-tertiary-container")
  })
})

describe("PracticeSet first-load failures", () => {
  beforeEach(() => { state.query = {} })

  it("renders the approved retryable error frame for a 500", () => {
    const html = renderFailure(500)
    expect(html).toContain('aria-label="Close"')
    expect(html).toContain("We couldn&#x27;t load this set")
    expect(html).toContain("Try again")
    expect(html).toContain("Back to Practice")
    expect(html).toContain("max-w-[300px]")
  })

  it.each([403, 404])("does not offer retry for %s", (status) => {
    const html = renderFailure(status)
    expect(html).toContain('aria-label="Close"')
    expect(html).not.toContain("Try again")
    expect(html).toContain("Back to Practice")
  })

  it("leaves offline failures with QueryState's offline view", () => {
    const html = renderFailure(0)
    expect(html).not.toContain('aria-label="Close"')
    expect(html).toContain("Try again")
    expect(html).toContain("Back to Practice")
  })

  it("keeps cached content on a failed refetch", () => {
    const html = renderFailure(500, { questions: [{ id: "q1" }], status: "in_progress", subjectCode: "bio" })
    expect(html).toContain("Cached practice")
    expect(html).not.toContain("Try again")
  })
})
