import type { ReactNode } from "react"
import { afterAll, afterEach, describe, expect, it, vi } from "vitest"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import { FakeEvent, byText, find, findAll, installFakeDom, mount, type FakeNode, type Mounted } from "./support/fakeDom"

/*
 * The challenge flow mounted for real: react-dom/client over the in-memory DOM in support/fakeDom.ts (D3.20,
 * no jsdom, no new dependency). The real WinRows, WinRow, ChallengeConfirm (with the kit's ConfirmModal inside
 * it) and ChallengeSheet run with their real reducer, refs and handlers. Only the two overlay shells are stood
 * in: `Modal` portals and locks scroll, `Sheet` is Radix, and neither belongs to this flow. Each stand-in
 * renders its children inline while open, so every button pressed below is the screen's own button.
 *
 * The network is the one thing mocked: `send` is the POST, `reconcile` is the status-only GET.
 */

// The DOM must exist before react-dom/client loads (it decides at load time), so it goes in first and the
// modules that reach React DOM are imported after it. React also checks `"oninput" in document` once at load
// to choose real input events over an old-IE polyfill; a fake document has no event handler properties.
const dom = installFakeDom()
Object.assign(dom.document, { oninput: null })

const net = vi.hoisted(() => ({ send: vi.fn(), reconcile: vi.fn(), toast: vi.fn() }))

vi.mock("@/lib/hooks/usePaperResultApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/hooks/usePaperResultApi")>()),
  useSendChallenge: () => ({ mutateAsync: net.send, isPending: false }),
  fetchFreshResult: () => net.reconcile(),
  useAnswerCrop: () => ({ url: null, onDecodeError() {} }),
}))
vi.mock("@/components/ui/toast", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/ui/toast")>()),
  useToast: () => ({ toast: (arg: { title: string }) => net.toast(arg.title), dismiss: vi.fn() }),
}))
vi.mock("@/lib/useNativeFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/useNativeFrame")>()),
  useNativeFrame: () => ({ platform: "other", phone: false, native: false }),
}))
vi.mock("@/components/ui/modal", async () => {
  const { createElement: el } = await import("react")
  return {
    Modal: ({ open, title, children, footer }: { open: boolean; title: string; children: ReactNode; footer?: ReactNode }) =>
      open ? el("div", { role: "dialog", "aria-label": title, "data-shell": "confirm" }, children, footer) : null,
  }
})
vi.mock("@/components/ui/sheet", async () => {
  const { createElement: el } = await import("react")
  return {
    Sheet: ({ open, children }: { open: boolean; children: ReactNode }) => (open ? children : null),
    SheetContent: ({ children }: { children: ReactNode }) => el("div", { role: "dialog", "data-shell": "sheet" }, children),
    SheetTitle: ({ children }: { children: ReactNode }) => el("h2", null, children),
    SheetDescription: ({ children }: { children: ReactNode }) => el("p", null, children),
  }
})

const { act, createElement: h } = await import("react")
const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query")
const { MemoryRouter } = await import("react-router-dom")
const { ApiError } = await import("@/lib/api")
const { winRows } = await import("@/portals/student/screens/result/resultModel")
const { WinRows } = await import("@/portals/student/screens/result/WinRows")

const REASON = "My working shows the gradient is two, which the scheme accepts."
/* The sentence a negative read shows. Written out, not imported, so the test states what the student reads. */
const NOT_SEEN_YET =
  "Nothing has shown up yet, but it may still be on its way. Your reason is kept here. Check again in a moment."

function paper(): PaperResult {
  const question: ResultQuestion = {
    questionResultId: "qr-1",
    questionId: "1",
    topic: "Straight lines · gradient",
    awardedMarks: 1,
    maxMarks: 4,
    lostMarks: 3,
    confidence: 0.95,
    feedback: "Gradient not found",
    schemeText: null,
    hasCrop: false,
    markerScored: true,
    pendingTeacher: false,
    selfReviewable: false,
    challenge: null,
    canChallenge: true,
    challengeBlock: null,
    // A confident mark: the confirm comes first, so the whole confirm-then-sheet path runs.
    confirmChallenge: true,
    minReasonChars: 20,
    needsSchemeTick: false,
  }
  return {
    attemptId: "a1",
    viewer: "student",
    subjectCode: "0580",
    awardedMarks: 10,
    maxMarks: 40,
    questions: [question],
    challengeLimit: 3,
    challengesUsed: 0,
    reviewer: { teacherName: "Ms. Hanna", className: "10B" },
  } as unknown as PaperResult
}

let view: Mounted | null = null
afterAll(() => dom.restore())
afterEach(async () => {
  await view?.unmount()
  view = null
  net.send.mockReset()
  net.reconcile.mockReset()
  net.toast.mockReset()
})

async function mountFlow(): Promise<FakeNode> {
  const result = paper()
  view = await mount(
    dom,
    h(
      QueryClientProvider,
      { client: new QueryClient() },
      h(MemoryRouter, null, h(WinRows, { result, rows: winRows(result), expanded: false, onExpand: () => {} })),
    ),
  )
  return view.container
}

function button(root: FakeNode, label: string): FakeNode {
  const node = find(root, byText("button", label))
  if (!node) throw new Error(`no button "${label}"`)
  return node
}
const shell = (root: FakeNode, name: "sheet" | "confirm") => find(root, (n) => n.getAttribute("data-shell") === name)
const textarea = (root: FakeNode) => find(root, (n) => n.nodeName === "TEXTAREA")
/* What the field shows. A browser reflects a textarea's initial `defaultValue` into `value`; the fake DOM does
   not, so a freshly mounted field (the reopened sheet) carries its text in `defaultValue`. */
const shownText = (field: FakeNode | null) => {
  const f = field as unknown as { value?: string; defaultValue?: string } | null
  return f?.value || f?.defaultValue || ""
}

/** A press dispatched without waiting for React: the handlers that run are the ones from the last commit. */
const press = (node: FakeNode) => node.dispatchEvent(new FakeEvent("click"))
/** Lets the mocked POST and GET settle. Inside one `act`, React commits nothing until the act ends. */
const settle = async () => {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 0))
}

/** Opens the row, answers the real confirm with "Yes, challenge", and types a reason into the real sheet. */
async function openSheetWithReason(root: FakeNode) {
  const toggle = find(root, (n) => n.getAttribute("data-row-toggle") === "qr-1")
  if (!toggle) throw new Error("no row toggle")
  await act(async () => press(toggle))
  await act(async () => press(button(root, "Challenge this mark")))
  expect(shell(root, "confirm"), "a confident mark asks first").not.toBeNull()
  expect(button(root, "Keep my mark")).toBeTruthy()
  await act(async () => press(button(root, "Yes, challenge")))
  expect(shell(root, "confirm")).toBeNull()
  const field = textarea(root)
  if (!field) throw new Error("no reason field")
  await act(async () => {
    ;(field as unknown as { value: string }).value = REASON
    field.dispatchEvent(new FakeEvent("input"))
  })
  expect(button(root, "Send challenge").hasAttribute("disabled")).toBe(false)
}

describe("challenge flow, mounted: the per-answer hold inside submitChallenge", () => {
  it("a second Send after a timed-out send has settled, but before React re-renders, posts nothing", async () => {
    const root = await mountFlow()
    await openSheetWithReason(root)
    net.send.mockRejectedValueOnce(new ApiError(504, "Gateway timeout"))
    net.send.mockResolvedValue(paper())
    net.reconcile.mockResolvedValue(paper())

    const sendButton = button(root, "Send challenge")
    await act(async () => {
      press(sendButton)
      await settle()
      // The first send is over (a timeout, then a read that shows nothing), and the one-at-a-time guard is
      // open again. Nothing has committed, so the screen still holds the enabled Send button and the handlers
      // from before the send, which believe nothing is unresolved: only the hold inside the send can refuse.
      expect(net.reconcile).toHaveBeenCalledTimes(1)
      expect(sendButton.hasAttribute("disabled")).toBe(false)
      press(sendButton)
      await settle()
    })

    expect(net.send).toHaveBeenCalledTimes(1)
    expect(net.toast).not.toHaveBeenCalled()
    // Once it renders, the only action is the status check, and pressing it asks the paper, never posts.
    await act(async () => {
      press(button(root, "Check status"))
      await settle()
    })
    expect(net.reconcile).toHaveBeenCalledTimes(2)
    expect(net.send).toHaveBeenCalledTimes(1)
  })
})

describe("challenge flow, mounted: a timeout or 5xx then a negative read is inconclusive, never a failure", () => {
  it.each([
    ["a dropped connection", () => new ApiError(0, "Failed to fetch")],
    ["a 503", () => new ApiError(503, "Service unavailable")],
  ])("after %s the answer stays unresolved: no alert, a status note, the draft kept read-only, no Send", async (_name, error) => {
    const root = await mountFlow()
    await openSheetWithReason(root)
    net.send.mockRejectedValueOnce(error())
    net.reconcile.mockResolvedValue(paper())

    await act(async () => {
      press(button(root, "Send challenge"))
      await settle()
    })

    const open = shell(root, "sheet")
    if (!open) throw new Error("the sheet closed on an inconclusive send")
    expect(findAll(open, (n) => n.getAttribute("role") === "alert").map((n) => n.textContent)).toEqual([])
    expect(findAll(open, (n) => n.getAttribute("role") === "status").map((n) => n.textContent)).toEqual([NOT_SEEN_YET])
    expect(find(open, byText("button", "Send challenge"))).toBeNull()
    expect(button(open, "Check status")).toBeTruthy()
    const field = textarea(open)
    expect(field?.hasAttribute("readOnly")).toBe(true)
    expect(shownText(field)).toBe(REASON)
    expect(net.toast).not.toHaveBeenCalled()

    // Closed and reopened it is still the same unresolved answer: no confirm, no Send, the draft intact.
    await act(async () => press(button(open, "Close")))
    expect(shell(root, "sheet")).toBeNull()
    await act(async () => press(button(root, "Challenge this mark")))
    expect(shell(root, "confirm")).toBeNull()
    const again = shell(root, "sheet")
    if (!again) throw new Error("the sheet did not reopen")
    expect(find(again, byText("button", "Send challenge"))).toBeNull()
    expect(button(again, "Check status")).toBeTruthy()
    expect(shownText(textarea(again))).toBe(REASON)
    expect(net.send).toHaveBeenCalledTimes(1)
  })
})
