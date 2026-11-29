import { afterAll, afterEach, describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import { byText, find, installFakeDom, mount, type Mounted } from "./support/fakeDom"

/* The shared S1 error state in its parent wording: a parent is never told "your result" or sent to "overview". */

const dom = installFakeDom()
Object.assign(dom.document, { oninput: null })
const { createElement: h } = await import("react")
const { ResultError } = await import("@/portals/student/screens/result/ResultStates")

let view: Mounted | null = null
afterAll(() => dom.restore())
afterEach(async () => {
  await view?.unmount()
  view = null
})

describe("ResultError", () => {
  it("speaks to a parent about the child's result and sends them back to progress", async () => {
    view = await mount(dom, h(ResultError, { parent: true, error: new ApiError(403, "forbidden"), onRetry() {}, onBack() {} }))
    const root = dom.document.body
    expect(find(root, byText("h2", "Couldn’t load the result."))).not.toBeNull()
    expect(find(root, byText("button", "Back to progress"))).not.toBeNull()
    expect(find(root, byText("p", "This result isn’t linked to your account."))).not.toBeNull()
  })

  it("keeps the student wording for a student", async () => {
    view = await mount(dom, h(ResultError, { error: new ApiError(403, "forbidden"), onRetry() {}, onBack() {} }))
    const root = dom.document.body
    expect(find(root, byText("h2", "Couldn’t load your result."))).not.toBeNull()
    expect(find(root, byText("button", "Back to overview"))).not.toBeNull()
    expect(find(root, byText("p", "That isn't yours to open."))).not.toBeNull()
  })
})
