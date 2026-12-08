import { afterAll, afterEach, describe, expect, it, vi } from "vitest"
import type { PaperResult as PaperResultData } from "@/lib/paperResultTypes"
import { REVEALED_KEY } from "@/portals/student/screens/result/revealChoreography"
import { byText, find, installFakeDom, mount, click, type Mounted } from "./support/fakeDom"

/*
 * The route root mounted for real over the in-memory DOM: PaperResult with its data hooks and router hooks
 * replaced by plain values, and the page body replaced by a probe that shows what the root hands it. What is
 * under test is the root's own decisions: when the reveal plays, and what an expand does to the URL state.
 */

const dom = installFakeDom()
Object.assign(dom.document, { oninput: null })

const env = vi.hoisted(() => ({
  paperId: "0",
  state: null as unknown,
  setSearchParams: vi.fn(),
  result: null as unknown,
}))

vi.mock("react-router-dom", () => ({
  useParams: () => ({ paperId: env.paperId }),
  useLocation: () => ({ state: env.state }),
  useNavigate: () => vi.fn(),
  useSearchParams: () => [new URLSearchParams(), env.setSearchParams],
}))
vi.mock("@/lib/hooks/useStudentApi", () => ({
  useResult: () => ({ data: { attemptId: (env.result as { attemptId: string }).attemptId }, isError: false }),
}))
vi.mock("@/lib/hooks/usePaperResultApi", () => ({
  usePaperResult: () => ({ data: env.result, isError: false }),
}))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: vi.fn() }) }))
vi.mock("@/lib/share", () => ({ shareResult: vi.fn() }))
vi.mock("@/portals/student/screens/result/ResultStates", () => ({
  ResultError: () => null, ResultNotFound: () => null, ResultSkeleton: () => null,
}))
vi.mock("@/portals/student/screens/result/PaperResultBody", async () => {
  const { createElement: el } = await import("react")
  return {
    PaperResultBody: (p: { result: PaperResultData; revealing: boolean; docked: boolean; onDocked: () => void; onExpand: () => void }) =>
      el("div", { "data-probe": `${p.result.attemptId} revealing=${p.revealing} docked=${p.docked}` },
        el("button", { onClick: p.onDocked }, "dock"),
        el("button", { onClick: p.onExpand }, "expand")),
  }
})

const { createElement: h } = await import("react")
const { PaperResult } = await import("@/portals/student/screens/PaperResult")

const store = new Map<string, string>()
Object.assign(window, {
  localStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) },
})

const paper = (attemptId: string) => ({ attemptId, viewer: "student" }) as unknown as PaperResultData
const probe = () => find(dom.document.body, (n) => n.getAttribute("data-probe") !== null)?.getAttribute("data-probe")

let view: Mounted | null = null
afterAll(() => dom.restore())
afterEach(async () => {
  await view?.unmount()
  view = null
  store.clear()
  env.state = null
  env.paperId = "0"
  env.setSearchParams.mockReset()
})

async function open(attemptId = "a1") {
  env.result = paper(attemptId)
  view = await mount(dom, h(PaperResult))
}

describe("PaperResult root", () => {
  it("reveals a mark this device has not revealed", async () => {
    await open()
    expect(probe()).toBe("a1 revealing=true docked=false")
  })

  it("does not replay the reveal on a reload of a live page whose state survives", async () => {
    env.state = { questions: [], attemptId: "a1" }
    store.set(REVEALED_KEY, JSON.stringify(["a1"]))
    await open()
    expect(probe()).toBe("a1 revealing=false docked=false")
  })

  it("records the reveal when the overlay docks, so the next open skips it", async () => {
    await open()
    await click(find(dom.document.body, byText("button", "dock"))!)
    expect(probe()).toBe("a1 revealing=false docked=true")
    expect(JSON.parse(store.get(REVEALED_KEY) ?? "[]")).toEqual(["a1"])
  })

  it("keeps the live state when the rows expand, so the page is still the live page", async () => {
    env.state = { questions: [], attemptId: "a1" }
    await open()
    await click(find(dom.document.body, byText("button", "expand"))!)
    expect(env.setSearchParams).toHaveBeenCalledTimes(1)
    const [update, options] = env.setSearchParams.mock.calls[0]
    expect(options).toEqual({ replace: true, state: env.state })
    expect(String(update(new URLSearchParams()))).toBe("q=all")
  })

  it("starts fresh when the route moves to another paper", async () => {
    await open()
    await click(find(dom.document.body, byText("button", "dock"))!)
    expect(probe()).toContain("docked=true")
    env.paperId = "1"
    env.result = paper("a2")
    await view!.render(h(PaperResult))
    expect(probe()).toBe("a2 revealing=true docked=false")
  })
})
