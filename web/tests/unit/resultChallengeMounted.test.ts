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
const reportClientError = vi.hoisted(() => vi.fn())

vi.mock("@/lib/clientErrors", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/clientErrors")>()),
  reportClientError,
}))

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
/* Written out, not imported, so the test states what the student reads. */
const NOT_SEEN_YET =
  "We haven’t seen your challenge yet. Your reason is kept here. Try again when you’re ready."

function paper(over: Partial<ResultQuestion> = {}): PaperResult {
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
    ...over,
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
  reportClientError.mockReset()
  vi.restoreAllMocks()
})

const client = new QueryClient()
/* The page as WinRows sees it: the same providers every time, so a re-render keeps WinRows mounted. */
const page = (result: PaperResult) =>
  h(
    QueryClientProvider,
    { client },
    h(MemoryRouter, null, h(WinRows, { result, rows: winRows(result), expanded: false, onExpand: () => {} })),
  )

async function mountFlow(over: Partial<ResultQuestion> = {}): Promise<FakeNode> {
  view = await mount(dom, page(paper(over)))
  return view.container
}

/** The page hands WinRows a newer paper, as a refetch does. */
async function rerender(result: PaperResult) {
  if (!view) throw new Error("nothing mounted")
  await view.render(page(result))
}

function button(root: FakeNode, label: string): FakeNode {
  const node = find(root, byText("button", label))
  if (!node) throw new Error(`no button "${label}"`)
  return node
}
const shell = (root: FakeNode, name: "sheet" | "confirm") => find(root, (n) => n.getAttribute("data-shell") === name)
/* The kit's field and tick (components/ui), never a bare native control: each carries the kit's marker. */
const textarea = (root: FakeNode) => find(root, (n) => n.nodeName === "TEXTAREA" && n.getAttribute("data-kit-field") === "textarea")
const tick = (root: FakeNode) => find(root, (n) => n.nodeName === "INPUT" && n.getAttribute("data-kit-field") === "checkbox")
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

/** Opens the row and answers the real confirm with "Yes, challenge". */
async function openSheet(root: FakeNode) {
  // The row may already be open (a re-rendered page keeps it open); a press on its toggle would close it.
  if (!find(root, byText("button", "Challenge this mark"))) {
    const toggle = find(root, (n) => n.getAttribute("data-row-toggle") === "qr-1")
    if (!toggle) throw new Error("no row toggle")
    await act(async () => press(toggle))
  }
  await act(async () => press(button(root, "Challenge this mark")))
  expect(shell(root, "confirm"), "a confident mark asks first").not.toBeNull()
  expect(button(root, "Keep my mark")).toBeTruthy()
  await act(async () => press(button(root, "Yes, challenge")))
  expect(shell(root, "confirm")).toBeNull()
}

/** Opens the sheet as above and types a reason into the real field. */
async function openSheetWithReason(root: FakeNode) {
  await openSheet(root)
  const field = textarea(root)
  if (!field) throw new Error("no reason field")
  await act(async () => {
    ;(field as unknown as { value: string }).value = REASON
    field.dispatchEvent(new FakeEvent("input"))
  })
  // A row that needs the scheme tick stays off until it is ticked; the tick's own test covers that.
  expect(button(root, "Send challenge").hasAttribute("disabled")).toBe(Boolean(tick(root)))
}

describe("challenge flow, mounted: unexpected faults after a confirmed send", () => {
  it.each(["Send challenge", "Try again"])("reports and refreshes when %s rejects after confirmation", async (label) => {
    const root = await mountFlow()
    await openSheetWithReason(root)
    if (label === "Try again") {
      net.send.mockRejectedValueOnce(new ApiError(503, "Service unavailable"))
      net.reconcile.mockResolvedValue(paper())
      await act(async () => {
        press(button(root, "Send challenge"))
        await settle()
      })
    }
    const invalidate = vi.spyOn(client, "invalidateQueries")
    const error = new Error("toaster gone")
    net.send.mockResolvedValueOnce(paper())
    net.toast.mockImplementationOnce(() => { throw error })

    await act(async () => {
      press(button(root, label))
      await settle()
    })

    expect(reportClientError.mock.calls).toEqual([[{ error, kind: "rejection" }]])
    expect(invalidate.mock.calls).toEqual([
      [{ queryKey: ["attempts", "a1", "result"] }],
      [{ queryKey: ["attempts", "a1", "result"] }],
    ])
    expect(net.toast).toHaveBeenCalledTimes(1)
    expect(shell(root, "sheet")).toBeNull()
  })
})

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
    // Once it renders, the only action is Try again: it asks the paper first, and posts once more only
    // because the paper still shows nothing.
    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })
    expect(net.reconcile).toHaveBeenCalledTimes(2)
    expect(net.send).toHaveBeenCalledTimes(2)
    expect(net.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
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
    expect(button(open, "Try again")).toBeTruthy()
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
    expect(button(again, "Try again")).toBeTruthy()
    expect(shownText(textarea(again))).toBe(REASON)
    expect(net.send).toHaveBeenCalledTimes(1)
  })
})

describe("challenge flow, mounted: the sheet's field and tick are the kit controls", () => {
  it("the reason field is named by its own label, and the tick is a labelled kit checkbox that gates Send", async () => {
    const root = await mountFlow({ needsSchemeTick: true })
    await openSheetWithReason(root)
    const field = textarea(root)
    if (!field) throw new Error("no kit reason field")
    const label = find(root, (n) => n.nodeName === "LABEL" && n.getAttribute("for") === field.getAttribute("id"))
    expect(label?.textContent).toBe("Justification")
    expect(label?.getAttribute("class")).toContain("sr-only")
    expect(field.getAttribute("class")).toContain("s1-why")

    const box = tick(root)
    if (!box) throw new Error("no kit tick")
    const kind = box as unknown as { type?: string }
    expect(kind.type ?? box.getAttribute("type")).toBe("checkbox")
    // The kit wraps the box in its label, so the sentence names it (and a tap on the sentence ticks it).
    let wrap: FakeNode | null = box.parentNode as FakeNode | null
    while (wrap && wrap.nodeName !== "LABEL") wrap = wrap.parentNode as FakeNode | null
    expect(wrap?.textContent).toBe("I have compared my answer with the mark scheme.")
    expect(button(root, "Send challenge").hasAttribute("disabled")).toBe(true)

    await act(async () => {
      ;(box as unknown as { checked: boolean }).checked = true
      box.dispatchEvent(new FakeEvent("click"))
    })
    expect(button(root, "Send challenge").hasAttribute("disabled")).toBe(false)
  })

  it("an unresolved send keeps the tick as sent, and it can no longer be changed", async () => {
    const root = await mountFlow({ needsSchemeTick: true })
    await openSheetWithReason(root)
    await act(async () => {
      const box = tick(root)!
      ;(box as unknown as { checked: boolean }).checked = true
      box.dispatchEvent(new FakeEvent("click"))
    })
    net.send.mockRejectedValueOnce(new ApiError(503, "Service unavailable"))
    net.reconcile.mockResolvedValue(paper({ needsSchemeTick: true }))
    await act(async () => {
      press(button(root, "Send challenge"))
      await settle()
    })
    const box = tick(root)
    expect(box?.hasAttribute("disabled")).toBe(true)
    expect((box as unknown as { checked: boolean }).checked).toBe(true)
    expect(textarea(root)?.hasAttribute("readOnly")).toBe(true)
  })
})

describe("challenge flow, mounted: an unresolved answer resolves", () => {
  /** A 503 and then a read that shows nothing: the answer is held, its sheet up in the unresolved mode. */
  async function leaveUnresolved(root: FakeNode) {
    await openSheetWithReason(root)
    net.send.mockRejectedValueOnce(new ApiError(503, "Service unavailable"))
    net.reconcile.mockResolvedValueOnce(paper())
    await act(async () => {
      press(button(root, "Send challenge"))
      await settle()
    })
    expect(button(root, "Try again")).toBeTruthy()
  }

  it("Try again that finds the first send landed says sent once, closes the sheet and never posts again", async () => {
    const root = await mountFlow()
    await leaveUnresolved(root)
    net.reconcile.mockResolvedValueOnce(paper({ challenge: { state: "open" } as ResultQuestion["challenge"], canChallenge: false }))

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })

    expect(net.reconcile).toHaveBeenCalledTimes(2)
    expect(net.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
    expect(shell(root, "sheet")).toBeNull()
    expect(findAll(root, (n) => n.getAttribute("role") === "alert")).toEqual([])
    expect(net.send).toHaveBeenCalledTimes(1)
  })

  it("the hold follows the live rows: once the paper stops offering the answer, a later offer can send again", async () => {
    const root = await mountFlow()
    await leaveUnresolved(root)

    // A refetch says the answer can no longer be challenged (here the paper's limit is used up), so the
    // unresolved sheet goes and the answer is settled by the paper, not by this screen's memory.
    await act(async () => rerender(paper({ canChallenge: false, challengeBlock: "limit" } as Partial<ResultQuestion>)))
    expect(shell(root, "sheet")).toBeNull()
    expect(find(root, byText("button", "Challenge this mark"))).toBeNull()

    // The paper offers it again: it is a fresh challenge, and its Send posts.
    await act(async () => rerender(paper()))
    await openSheetWithReason(root)
    net.send.mockResolvedValueOnce(paper())
    await act(async () => {
      press(button(root, "Send challenge"))
      await settle()
    })
    expect(net.send).toHaveBeenCalledTimes(2)
    expect(net.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
  })
})

describe("challenge flow, mounted: after a server error the student can send again without reloading", () => {
  const SENT = "Challenge sent. Ms. Hanna will take a look."
  const landed = () => paper({ challenge: { state: "open" } as ResultQuestion["challenge"], canChallenge: false })
  const refusal = (code: string, message: string) => {
    const err = new ApiError(409, "conflict")
    err.detail = { code, message }
    return err
  }

  /** A failed send and a read that shows nothing: the sheet is up in its failed state, the draft kept. */
  async function failSend(root: FakeNode, error: InstanceType<typeof ApiError>) {
    await openSheetWithReason(root)
    net.send.mockRejectedValueOnce(error)
    net.reconcile.mockResolvedValueOnce(paper())
    await act(async () => {
      press(button(root, "Send challenge"))
      await settle()
    })
    const open = shell(root, "sheet")
    if (!open) throw new Error("the sheet closed on a failed send")
    expect(findAll(open, (n) => n.getAttribute("role") === "status").map((n) => n.textContent)).toEqual([NOT_SEEN_YET])
    expect(shownText(textarea(open))).toBe(REASON)
    expect(find(open, byText("button", "Send challenge"))).toBeNull()
    expect(button(open, "Try again").hasAttribute("disabled")).toBe(false)
    expect(net.send).toHaveBeenCalledTimes(1)
  }

  it.each([
    ["a 500", () => new ApiError(500, "Internal server error")],
    ["a dropped connection", () => new ApiError(0, "Failed to fetch")],
  ])("%s, then Try again: the paper is read first, the kept draft is posted once more, and it is sent", async (_name, error) => {
    const root = await mountFlow()
    await failSend(root, error())
    const order: string[] = []
    net.reconcile.mockImplementationOnce(async () => {
      order.push("read")
      return paper()
    })
    net.send.mockImplementationOnce(async () => {
      order.push("post")
      return landed()
    })

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })

    expect(order).toEqual(["read", "post"])
    expect(net.send).toHaveBeenCalledTimes(2)
    expect(net.send.mock.calls[1][0]).toEqual({ attemptId: "a1", questionResultId: "qr-1", reason: REASON, comparedWithScheme: false })
    expect(net.send.mock.calls[1][0]).toEqual(net.send.mock.calls[0][0])
    expect(net.toast.mock.calls).toEqual([[SENT]])
    expect(shell(root, "sheet")).toBeNull()
  })

  it("a 500 whose send did land: Try again finds it on the paper, says sent, and never posts a second time", async () => {
    const root = await mountFlow()
    await failSend(root, new ApiError(500, "Internal server error"))
    net.reconcile.mockResolvedValueOnce(landed())
    net.send.mockResolvedValue(landed())

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })

    expect(net.reconcile).toHaveBeenCalledTimes(2)
    expect(net.send).toHaveBeenCalledTimes(1)
    expect(net.toast.mock.calls).toEqual([[SENT]])
    expect(shell(root, "sheet")).toBeNull()
  })

  it("a resend told 'already sent' counts as sent: the sent toast, not the refusal, and the sheet closes", async () => {
    const root = await mountFlow()
    await failSend(root, new ApiError(503, "Service unavailable"))
    net.reconcile.mockResolvedValueOnce(paper())
    net.send.mockRejectedValueOnce(refusal("already_sent", "You have already challenged this answer."))

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })

    expect(net.send).toHaveBeenCalledTimes(2)
    expect(net.toast.mock.calls).toEqual([[SENT]])
    expect(shell(root, "sheet")).toBeNull()
    expect(findAll(root, (n) => n.getAttribute("role") === "alert")).toEqual([])
  })

  it("rapid presses on Try again make one read and one post, and the button is off while it is in flight", async () => {
    const root = await mountFlow()
    await failSend(root, new ApiError(500, "Internal server error"))
    let finishRead: (value: PaperResult) => void = () => {}
    let finishPost: (value: PaperResult) => void = () => {}
    net.reconcile.mockImplementationOnce(() => new Promise<PaperResult>((resolve) => { finishRead = resolve }))
    net.send.mockImplementationOnce(() => new Promise<PaperResult>((resolve) => { finishPost = resolve }))

    const again = button(root, "Try again")
    await act(async () => {
      // Three presses before React has re-rendered: the handlers are the same ones, the button still enabled.
      press(again)
      press(again)
      press(again)
      await settle()
    })
    expect(net.reconcile).toHaveBeenCalledTimes(2)
    // Rendered, the action is busy and inert, and the sheet cannot be closed under it.
    const busy = button(root, "Trying again…")
    expect(busy.hasAttribute("disabled")).toBe(true)
    expect(button(root, "Close").hasAttribute("disabled")).toBe(true)
    await act(async () => {
      press(busy)
      finishRead(paper())
      await settle()
      press(busy)
      press(again)
      await settle()
    })
    expect(net.send).toHaveBeenCalledTimes(2)
    await act(async () => {
      finishPost(landed())
      await settle()
    })

    expect(net.reconcile).toHaveBeenCalledTimes(2)
    expect(net.send).toHaveBeenCalledTimes(2)
    expect(net.toast.mock.calls).toEqual([[SENT]])
    expect(shell(root, "sheet")).toBeNull()
  })

  it("a resend that fails again keeps the draft and Try again; each further press reads and posts once", async () => {
    const root = await mountFlow()
    await failSend(root, new ApiError(500, "Internal server error"))
    net.reconcile.mockResolvedValue(paper())
    net.send.mockRejectedValueOnce(new ApiError(502, "Bad gateway"))

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })
    const open = shell(root, "sheet")
    if (!open) throw new Error("the sheet closed on a failed resend")
    expect(net.send).toHaveBeenCalledTimes(2)
    expect(net.reconcile).toHaveBeenCalledTimes(2)
    expect(shownText(textarea(open))).toBe(REASON)
    expect(findAll(open, (n) => n.getAttribute("role") === "status").map((n) => n.textContent)).toEqual([NOT_SEEN_YET])
    expect(net.toast).not.toHaveBeenCalled()

    net.send.mockResolvedValueOnce(landed())
    await act(async () => {
      press(button(open, "Try again"))
      await settle()
    })
    expect(net.send).toHaveBeenCalledTimes(3)
    expect(net.toast.mock.calls).toEqual([[SENT]])
  })

  it("Try again that cannot read the paper posts nothing and keeps the draft", async () => {
    const root = await mountFlow()
    await failSend(root, new ApiError(0, "Failed to fetch"))
    net.reconcile.mockRejectedValueOnce(new ApiError(0, "Failed to fetch"))

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })

    expect(net.send).toHaveBeenCalledTimes(1)
    expect(shownText(textarea(root))).toBe(REASON)
    expect(findAll(root, (n) => n.getAttribute("role") === "status").map((n) => n.textContent)).toEqual([
      "We can’t tell yet whether your challenge went through. Your reason is kept here. Try again in a moment.",
    ])
    expect(button(root, "Try again").hasAttribute("disabled")).toBe(false)
  })

  it("a cooldown keeps the draft read-only and the next retry can find the original send", async () => {
    const root = await mountFlow()
    await failSend(root, new ApiError(500, "Internal server error"))
    net.reconcile.mockResolvedValueOnce(paper()).mockResolvedValueOnce(landed())
    net.send.mockRejectedValueOnce(new ApiError(429, "slow down"))

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })

    expect(shownText(textarea(root))).toBe(REASON)
    expect(textarea(root)?.hasAttribute("readOnly")).toBe(true)
    expect(find(root, byText("button", "Send challenge"))).toBeNull()
    expect(findAll(root, (n) => n.getAttribute("role") === "status").map((n) => n.textContent)).toEqual([
      "Something went wrong on our side. Trying again is safe.",
    ])
    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })
    expect(net.reconcile).toHaveBeenCalledTimes(3)
    expect(net.send).toHaveBeenCalledTimes(2)
    expect(net.toast.mock.calls).toEqual([[SENT]])
    expect(shell(root, "sheet")).toBeNull()
  })

  it("a resend the server rejects as invalid goes back to an editable draft with the server's sentence and Send", async () => {
    const root = await mountFlow()
    await failSend(root, new ApiError(500, "Internal server error"))
    const invalid = new ApiError(422, "unprocessable")
    invalid.detail = "Say a little more about why."
    net.reconcile.mockResolvedValueOnce(paper())
    net.send.mockRejectedValueOnce(invalid)

    await act(async () => {
      press(button(root, "Try again"))
      await settle()
    })

    const open = shell(root, "sheet")
    if (!open) throw new Error("the sheet closed on an invalid resend")
    expect(findAll(open, (n) => n.getAttribute("role") === "alert").map((n) => n.textContent)).toEqual(["Say a little more about why."])
    expect(find(open, byText("button", "Try again"))).toBeNull()
    const field = textarea(open)
    expect(field?.hasAttribute("readOnly")).toBe(false)
    expect(shownText(field)).toBe(REASON)
    net.send.mockResolvedValueOnce(landed())
    await act(async () => {
      press(button(open, "Send challenge"))
      await settle()
    })
    expect(net.send).toHaveBeenCalledTimes(3)
    expect(net.toast.mock.calls).toEqual([[SENT]])
  })
})
