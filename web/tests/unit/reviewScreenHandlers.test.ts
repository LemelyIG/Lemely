import { beforeEach, describe, expect, it, vi } from "vitest"

/*
 * ReviewScreen called as a function. React's state hooks are replaced by a slot store that survives
 * between calls, so a test can press something and render again, with no DOM and no react-dom.
 */
const h = vi.hoisted(() => ({
  slots: [] as unknown[],
  refs: [] as { current: unknown }[],
  si: 0,
  ri: 0,
  effects: [] as (() => unknown)[],
  listeners: [] as ((e: unknown) => void)[],
  unload: [] as ((e: unknown) => void)[],
  dueArgs: [] as unknown[][],
  blockerFn: null as null | (() => boolean),
  blocker: { state: "unblocked" } as { state: string; proceed?: () => void; reset?: () => void },
  home: { data: undefined as unknown, isFetching: false },
  homeEnabled: [] as boolean[],
  grade: vi.fn(),
  due: { data: undefined as unknown, status: "success", error: null, refetch: vi.fn() },
  mutateAsync: vi.fn(),
  navigate: vi.fn(),
  haptic: vi.fn(),
  confirm: vi.fn(),
}))

vi.mock("react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react")>()),
  useState: (init: unknown) => {
    const k = h.si++
    if (!(k in h.slots)) h.slots[k] = typeof init === "function" ? (init as () => unknown)() : init
    return [h.slots[k], (v: unknown) => { h.slots[k] = typeof v === "function" ? (v as (p: unknown) => unknown)(h.slots[k]) : v }]
  },
  useId: () => "session-1",
  useRef: (init: unknown) => {
    const k = h.ri++
    return (h.refs[k] ??= { current: init })
  },
  useEffect: (fn: () => unknown) => { h.effects.push(fn) },
  useLayoutEffect: (fn: () => unknown) => { h.effects.push(fn) },
}))
// `h.navigate` records route changes that actually happened. The router's blocker sits in front of
// it: a blocked navigation parks in `h.blocker` until `proceed` or `reset`, like react-router's.
function gate(to: string) {
  if (h.blockerFn?.()) {
    h.blocker = {
      state: "blocked",
      proceed: () => { h.blocker = { state: "unblocked" }; h.navigate(to) },
      reset: () => { h.blocker = { state: "unblocked" } },
    }
  } else h.navigate(to)
}
vi.mock("react-router-dom", () => ({
  useNavigate: () => gate,
  useBlocker: (fn: () => boolean) => { h.blockerFn = fn; return h.blocker },
  useSearchParams: () => [new URLSearchParams("deck=d1")],
}))
vi.mock("@/lib/hooks/useStudentHomeApi", () => ({
  useStudentHome: (enabled: boolean) => { h.homeEnabled.push(enabled); return h.home },
}))
vi.mock("@/lib/haptics", () => ({ haptic: h.haptic }))
// The screen is rendered as a function with no DOM, so the dialog is a stub whose props the tests read.
vi.mock("@/components/ui/confirm-modal", () => ({ ConfirmModal: () => null }))
vi.mock("@/lib/hooks/useReferenceApi", () => ({ useSubjectName: () => "Maths" }))
vi.mock("@/lib/hooks/useFlashcardApi", () => ({
  useDueSession: (...args: unknown[]) => { h.dueArgs.push(args); return h.due },
  useFlashcardDeck: () => ({ data: { title: "Vectors", origin: "manual", topic: null, marksLost: null, subjectCode: "0580" } }),
  useReviewCard: () => ({ mutateAsync: h.mutateAsync }),
}))
vi.stubGlobal("window", { addEventListener: (t: string, f: (e: unknown) => void) => { (t === "beforeunload" ? h.unload : h.listeners).push(f) }, removeEventListener: () => {}, matchMedia: () => ({ matches: false }), confirm: h.confirm })

import { ConfirmModal } from "@/components/ui/confirm-modal"
import { Kbd } from "@/components/ui/kbd"
import { ReviewCard } from "@/portals/student/screens/flashcards/ReviewCard"
import { ReviewDone } from "@/portals/student/screens/flashcards/ReviewDone"
import { ReviewScreen } from "@/portals/student/screens/flashcards/ReviewScreen"

type El = { type: unknown; key?: string | null; props: Record<string, unknown> }
function findAll(node: unknown, match: (el: El) => boolean, found: El[] = []): El[] {
  if (Array.isArray(node)) node.forEach((n) => findAll(n, match, found))
  else if (node && typeof node === "object" && "props" in node) {
    const el = node as El
    if (match(el)) found.push(el)
    findAll(el.props.children, match, found)
  }
  return found
}

const card = (id: string) => ({
  id, front: `Front ${id}`, back: `Back ${id}`, source: "manual",
  nextIntervalDays: { again: 0, hard: 1, good: 3, easy: 7 },
})

function render() {
  h.si = 0
  h.ri = 0
  h.effects = []
  h.listeners = []
  h.unload = []
  h.dueArgs = []
  h.homeEnabled = []
  // ReviewScreen only picks the scope and keys ScopedReview, which owns every hook.
  const scoped = ReviewScreen() as unknown as { type: (p: unknown) => unknown; props: unknown }
  const tree = scoped.type(scoped.props)
  for (const e of h.effects) e()
  return tree
}
/** The first render takes the snapshot; the second shows the card. */
function start() {
  render()
  return render()
}
const press = (target: unknown, key: string, modifiers: Record<string, boolean> = {}) => {
  const preventDefault = vi.fn()
  h.listeners.at(-1)?.({ key, target, preventDefault, ...modifiers })
  return preventDefault
}
const gradeButton = (tree: unknown, label: string) =>
  findAll(tree, (e) => e.type === "button" && JSON.stringify(e.props.children).includes(`"${label}`))[0]
const banner = (tree: unknown) => findAll(tree, (e) => e.type === "div" && typeof e.props.className === "string" && e.props.className.includes("bg-tertiary-container"))[0]
const focusable = (own: boolean) => ({
  closest: (sel: string) => (sel.startsWith("button") ? { hasAttribute: (n: string) => own && n === "data-review-primary" } : null),
})
const plainTarget = { closest: () => null }
const exitModal = (tree: unknown) => findAll(tree, (e) => e.type === ConfirmModal)[0]
const endButton = (tree: unknown) => findAll(tree, (e) => e.props["aria-label"] === "End review")[0]
const click = (el: El) => (el.props.onClick as () => void)()
const settle = async () => { await Promise.resolve(); await Promise.resolve() }
/** Reveal the current card and rate it Good; returns the tree rendered after the rating. */
function rateCurrentGood() {
  press(plainTarget, " ")
  click(gradeButton(render(), "Good"))
  return render()
}
const BACK_TO = "/student/flashcards/deck/d1"

beforeEach(() => {
  h.slots = []
  h.refs = []
  h.mutateAsync = vi.fn().mockResolvedValue({ grade: "good", xpAwarded: 2, card: { id: "a" } })
  h.navigate.mockClear()
  h.blocker = { state: "unblocked" }
  h.blockerFn = null
  h.home = { data: undefined, isFetching: false }
  h.haptic.mockClear()
  h.confirm.mockReset()
  h.due = {
    data: { cards: [card("a"), card("b")], totalDue: 2, nextDueAt: null, againDelayMinutes: 10, upcoming: [] },
    status: "success", error: null, refetch: vi.fn(),
  }
})

describe("review screen: grading", () => {
  it("retries all failures even when another failure settles before render", async () => {
    let rejectSecond!: (e: Error) => void
    h.mutateAsync.mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(new Promise((_resolve, reject) => { rejectSecond = reject }))
      .mockResolvedValue({ grade: "good", xpAwarded: 2, card: { id: "a" } })
    start()
    press(plainTarget, " ")
    ;(gradeButton(render(), "Good").props.onClick as () => void)()
    await Promise.resolve(); await Promise.resolve()
    render()
    press(plainTarget, " ")
    const secondTree = render()
    const staleRetry = findAll(banner(secondTree), (e) => e.type === "button")[0]
    ;(gradeButton(secondTree, "Good").props.onClick as () => void)()
    rejectSecond(new Error("offline"))
    await Promise.resolve(); await Promise.resolve()
    ;(staleRetry.props.onClick as () => void)()
    expect(h.mutateAsync).toHaveBeenCalledTimes(4)
    expect(h.mutateAsync.mock.calls.slice(2).map(([v]) => v.cardId)).toEqual(["a", "b"])
  })

  it("announces unsaved ratings in a persistent status", async () => {
    h.mutateAsync.mockRejectedValueOnce(new Error("offline"))
    const first = start()
    expect(findAll(first, (e) => e.props.role === "status")).toHaveLength(1)
    rateCurrentGood()
    await settle()
    const tree = render()
    expect(findAll(tree, (e) => e.props.role === "status")).toHaveLength(1)
    expect(JSON.stringify(findAll(tree, (e) => e.props.role === "status")[0].props.children)).toContain("1 rating not saved yet")
  })

  it("reports completed cards as progress", () => {
    const tree = start()
    expect(findAll(tree, (e) => e.props.role === "progressbar")[0].props["aria-valuenow"]).toBe(0)
  })
  it("sends one grade per card however many times it is pressed", () => {
    let tree = start()
    press(plainTarget, " ")
    tree = render()
    const good = gradeButton(tree, "Good")
    ;(good.props.onClick as () => void)()
    ;(good.props.onClick as () => void)()
    expect(h.mutateAsync).toHaveBeenCalledTimes(1)
    expect(h.mutateAsync.mock.calls[0][0]).toMatchObject({ cardId: "a", grade: "good" })
    expect(typeof h.mutateAsync.mock.calls[0][0].clientReviewId).toBe("string")
  })

  it("moves to the next card before the request settles", () => {
    start()
    press(plainTarget, " ")
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    ;(gradeButton(render(), "Easy").props.onClick as () => void)()
    const card2 = findAll(render(), (e) => e.type === ReviewCard)[0]
    expect((card2.props.card as { id: string }).id).toBe("b")
    expect(card2.props.revealed).toBe(false)
  })

  it("a failed grade keeps the student's place and offers Retry with the same key", async () => {
    h.mutateAsync.mockRejectedValueOnce(new Error("offline"))
    start()
    press(plainTarget, " ")
    ;(gradeButton(render(), "Good").props.onClick as () => void)()
    await Promise.resolve()
    await Promise.resolve()
    const tree = render()
    expect((findAll(tree, (e) => e.type === ReviewCard)[0].props.card as { id: string }).id).toBe("b")
    expect(JSON.stringify(banner(tree).props.children)).toContain("1 rating not saved yet")

    const first = h.mutateAsync.mock.calls[0][0]
    const retry = findAll(banner(tree), (e) => e.type === "button")[0]
    ;(retry.props.onClick as () => void)()
    ;(retry.props.onClick as () => void)()
    expect(h.mutateAsync).toHaveBeenCalledTimes(2)
    expect(h.mutateAsync.mock.calls[1][0]).toEqual(first)
  })
})

describe("review screen: leaving", () => {
  it("is closed on entry and never uses window.confirm", () => {
    const modal = exitModal(start())
    expect(modal.props.open).toBe(false)
    expect(modal.props).toMatchObject({ title: "Leave review?", confirmLabel: "Leave review", cancelLabel: "Keep reviewing" })
    expect(h.confirm).not.toHaveBeenCalled()
  })

  it("leaves at once, with no dialog, when every rating is saved", async () => {
    start()
    rateCurrentGood()
    await settle()
    const tree = render()
    click(endButton(tree))
    expect(h.navigate).toHaveBeenCalledWith(BACK_TO)
    expect(exitModal(render()).props.open).toBe(false)
    expect(h.confirm).not.toHaveBeenCalled()
  })

  it("leaves at once on a fresh session", () => {
    click(endButton(start()))
    expect(h.navigate).toHaveBeenCalledWith(BACK_TO)
    expect(exitModal(render()).props.open).toBe(false)
  })

  it("opens the dialog instead of leaving while a rating is still in flight", () => {
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    start()
    const tree = rateCurrentGood()
    click(endButton(tree))
    expect(h.navigate).not.toHaveBeenCalled()
    expect(exitModal(render()).props.open).toBe(true)
    expect(h.confirm).not.toHaveBeenCalled()
  })

  it("opens the dialog instead of leaving while a rating has failed", async () => {
    h.mutateAsync.mockRejectedValueOnce(new Error("offline"))
    start()
    rateCurrentGood()
    await settle()
    const tree = render()
    expect(JSON.stringify(banner(tree).props.children)).toContain("1 rating not saved yet")
    click(endButton(tree))
    expect(h.navigate).not.toHaveBeenCalled()
    expect(exitModal(render()).props.open).toBe(true)
    expect(h.confirm).not.toHaveBeenCalled()
  })

  it("reads the latest session, so a stale End handler still asks", () => {
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    const staleEnd = endButton(start())
    rateCurrentGood()
    click(staleEnd)
    expect(h.navigate).not.toHaveBeenCalled()
    expect(exitModal(render()).props.open).toBe(true)
  })

  it("asks from the done screen too while a rating is in flight", () => {
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    start()
    rateCurrentGood()
    const done = findAll(rateCurrentGood(), (e) => e.type === ReviewDone)[0]
    expect(done).toBeDefined()
    ;(done.props.onBack as () => void)()
    expect(h.navigate).not.toHaveBeenCalled()
    const tree = render()
    expect(exitModal(tree).props.open).toBe(true)
    expect(findAll(tree, (e) => e.type === ReviewDone)).toHaveLength(1)
  })

  it("leaves from the done screen at once when everything is saved", async () => {
    start()
    rateCurrentGood()
    const done = findAll(rateCurrentGood(), (e) => e.type === ReviewDone)[0]
    await settle()
    ;(done.props.onBack as () => void)()
    expect(h.navigate).toHaveBeenCalledWith(BACK_TO)
    expect(exitModal(render()).props.open).toBe(false)
  })

  it("confirming navigates away and closes the dialog", () => {
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    start()
    click(endButton(rateCurrentGood()))
    const modal = exitModal(render())
    expect(modal.props.open).toBe(true)
    ;(modal.props.onConfirm as () => void)()
    expect(h.navigate).toHaveBeenCalledTimes(1)
    expect(h.navigate).toHaveBeenCalledWith(BACK_TO)
    expect(exitModal(render()).props.open).toBe(false)
  })

  it("cancelling closes the dialog and keeps the student in the review", () => {
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    start()
    click(endButton(rateCurrentGood()))
    ;(exitModal(render()).props.onCancel as () => void)()
    const tree = render()
    expect(exitModal(tree).props.open).toBe(false)
    expect(h.navigate).not.toHaveBeenCalled()
    expect((findAll(tree, (e) => e.type === ReviewCard)[0].props.card as { id: string }).id).toBe("b")
  })

  it("ignores rating keys while the dialog is open", () => {
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    start()
    press(plainTarget, " ")
    click(gradeButton(render(), "Good"))
    render()
    press(plainTarget, " ")
    render()
    click(endButton(render()))
    render()
    expect(h.mutateAsync).toHaveBeenCalledTimes(1)
    expect(press(plainTarget, "3")).not.toHaveBeenCalled()
    expect(h.mutateAsync).toHaveBeenCalledTimes(1)
  })
})

describe("review screen: keyboard", () => {
  it("flips when the focused review card receives Space", () => {
    start()
    expect(press(focusable(true), " ")).toHaveBeenCalled()
    expect(findAll(render(), (e) => e.type === ReviewCard)[0].props.revealed).toBe(true)
    h.si = 0; h.ri = 0; h.effects = []
    const tree = ReviewCard({ card: card("a") as never, revealed: false, onReveal: vi.fn(), onGrade: vi.fn() })
    expect(findAll(tree, (e) => e.props.role === "button")[0].props).toHaveProperty("data-review-primary", "")
  })

  it("ignores modified and repeated grading keys", () => {
    start()
    press(plainTarget, " ")
    render()
    for (const modifier of ["ctrlKey", "metaKey", "altKey", "repeat"]) {
      expect(press(plainTarget, "3", { [modifier]: true })).not.toHaveBeenCalled()
    }
    expect(h.mutateAsync).not.toHaveBeenCalled()
  })

  it("keys each ReviewCard by card id and marks Show answer as primary", () => {
    const tree = start()
    expect(findAll(tree, (e) => e.type === ReviewCard)[0].key).toBe("a")
    expect(findAll(tree, (e) => e.type === "button" && e.props["data-review-primary"] === "")).toHaveLength(1)
  })

  it("focuses Show answer on entry and the card after reveal", () => {
    start()
    const focus = vi.fn()
    const actionRef = h.refs.find((r) => r.current === null)
    expect(actionRef).toBeDefined()
    actionRef!.current = { focus }
    render()
    expect(focus).toHaveBeenCalled()
    h.si = 0; h.ri = 0; h.refs = []; h.effects = []
    ReviewCard({ card: card("a") as never, revealed: true, onReveal: vi.fn(), onGrade: vi.fn() })
    const surfaceFocus = vi.fn()
    // refs[0] is the card's frame, refs[1] the focusable face that also scrolls.
    const frames: Array<() => void> = []
    const cancelFrame = vi.fn()
    // Only these two are replaced and put back: the file stubs other globals (window) that the later tests need.
    const g = globalThis as unknown as Record<string, unknown>
    const saved = { requestAnimationFrame: g.requestAnimationFrame, cancelAnimationFrame: g.cancelAnimationFrame }
    g.requestAnimationFrame = (callback: () => void) => frames.push(callback)
    g.cancelAnimationFrame = cancelFrame
    const listeners = new Map<string, () => void>()
    const face = { focus: surfaceFocus, scrollTop: 40, addEventListener: (type: string, fn: () => void) => { listeners.set(type, fn) }, removeEventListener: vi.fn() }
    h.refs[1].current = face
    try {
      h.effects.forEach((effect) => effect())
      expect(surfaceFocus).toHaveBeenCalled()
      expect(face.scrollTop, "the flip resets the face's scroll to its top").toBe(0)
      // A key scroll that was still animating lands after the reset: the held reset takes it straight back.
      face.scrollTop = 13
      frames.shift()!()
      expect(face.scrollTop, "an in-flight scroll does not leave the answer part-way down").toBe(0)
      // The reader scrolls for themselves: the hold lets go.
      expect([...listeners.keys()].sort()).toEqual(["keydown", "pointerdown", "touchstart", "wheel"])
      listeners.get("wheel")!()
      expect(cancelFrame).toHaveBeenCalled()
    } finally {
      g.requestAnimationFrame = saved.requestAnimationFrame
      g.cancelAnimationFrame = saved.cancelAnimationFrame
    }
  })
  it("Space flips, then 1 to 4 rate", () => {
    start()
    expect(press(plainTarget, "1")).not.toHaveBeenCalled()
    expect(press(plainTarget, " ")).toHaveBeenCalled()
    render()
    press(plainTarget, "3")
    expect(h.mutateAsync.mock.calls[0][0]).toMatchObject({ cardId: "a", grade: "good" })
  })

  it("ignores keys typed inside an input", () => {
    start()
    const input = { closest: (s: string) => (s.startsWith("input") ? {} : null) }
    expect(press(input, " ")).not.toHaveBeenCalled()
  })

  it("leaves Space and Enter to a focused End or Retry button", () => {
    start()
    expect(press(focusable(false), "Enter")).not.toHaveBeenCalled()
    expect(press(focusable(false), " ")).not.toHaveBeenCalled()
    expect(press(focusable(true), "Enter")).toHaveBeenCalled()
  })
})

describe("review screen: accessibility", () => {
  it("names the active review with one heading, since the immersive shell has none", () => {
    const tree = start()
    const headings = findAll(tree, (e) => e.type === "h1")
    expect(headings).toHaveLength(1)
    expect(headings[0].props.children).toBe("Review flashcards")
  })

  it("marks the screen's own sync live region so e2e can tell it from the shell's status regions", () => {
    const [region] = findAll(start(), (e) => e.props.role === "status")
    expect(region.props["data-testid"]).toBe("review-sync-status")
    expect(region.props.children).toBeNull()
  })

  it("the sync banner's Retry is at least 44px in both directions", async () => {
    h.mutateAsync.mockRejectedValueOnce(new Error("offline"))
    start()
    rateCurrentGood()
    await settle()
    const retry = findAll(banner(render()), (e) => e.type === "button")[0]
    const classes = String(retry.props.className).split(/\s+/)
    expect(classes).toContain("min-h-11")
    expect(classes).toContain("min-w-11")
    expect(classes).toContain("px-2")
  })

  it("each grade button announces its label alone and names its key as a shortcut", () => {
    start()
    press(plainTarget, " ")
    const tree = render()
    const group = findAll(tree, (e) => e.props.role === "group")[0]
    const buttons = findAll(group, (e) => e.type === "button")
    expect(buttons.map((b) => b.props["aria-keyshortcuts"])).toEqual(["1", "2", "3", "4"])
    for (const b of buttons) {
      const kbd = findAll(b, (e) => e.type === Kbd)
      expect(kbd).toHaveLength(1)
      expect(kbd[0].props["aria-hidden"]).toBe(true)
    }
  })
})

describe("review screen: every way out of unsaved ratings", () => {
  it("holds browser Back, a shell link or any other route change while a rating has failed", async () => {
    h.mutateAsync.mockRejectedValueOnce(new Error("offline"))
    start()
    rateCurrentGood()
    await settle()
    render()
    expect(h.blockerFn?.()).toBe(true)
    gate("/student/home") // not the screen's own End button
    expect(h.navigate).not.toHaveBeenCalled()
    const modal = exitModal(render())
    expect(modal.props.open).toBe(true)
    // The router owns the held navigation, so the dialog must not push a history entry of its own.
    expect(modal.props.historyEntry).toBe(false)
    ;(modal.props.onConfirm as () => void)()
    expect(h.navigate).toHaveBeenCalledWith("/student/home")
  })

  it("holds a route change while a rating is still in flight, and cancelling keeps the review", () => {
    h.mutateAsync.mockReturnValue(new Promise(() => {}))
    start()
    rateCurrentGood()
    gate("/student/home")
    expect(h.navigate).not.toHaveBeenCalled()
    ;(exitModal(render()).props.onCancel as () => void)()
    expect(exitModal(render()).props.open).toBe(false)
    expect(h.navigate).not.toHaveBeenCalled()
  })

  it("lets a route change through when nothing is unsaved", async () => {
    start()
    rateCurrentGood()
    await settle()
    render()
    expect(h.blockerFn?.()).toBe(false)
    gate("/student/home")
    expect(h.navigate).toHaveBeenCalledWith("/student/home")
  })

  it("warns before the tab closes or reloads only while ratings are unsaved", async () => {
    start()
    expect(h.unload).toHaveLength(0)
    h.mutateAsync.mockRejectedValueOnce(new Error("offline"))
    rateCurrentGood()
    await settle()
    render()
    expect(h.unload).toHaveLength(1)
    const event = { preventDefault: vi.fn(), returnValue: undefined as unknown }
    h.unload[0](event)
    expect(event.preventDefault).toHaveBeenCalled()
  })
})

describe("review screen: a fresh snapshot per visit", () => {
  it("asks for a due session under an id unique to this visit, never a cached earlier one", () => {
    start()
    expect(h.dueArgs[0]).toEqual([{ deckId: "d1" }, "session-1"])
  })
})

describe("review screen: Today ring on the done screen", () => {
  const finish = () => {
    start()
    rateCurrentGood()
    return findAll(rateCurrentGood(), (e) => e.type === ReviewDone)[0]
  }
  const home = { goals: { practice: true, flashcards: false, paperThisWeek: true }, winBack: [], floor: [], todaySessions: [] }

  it("is wired to Home's goals once the refetch has landed", () => {
    h.home = { data: home, isFetching: false }
    expect(finish().props.today).toEqual([1, 0, 1])
  })

  it("is withheld while Home is still refetching, rather than showing stale goals", () => {
    h.home = { data: home, isFetching: true }
    expect(finish().props.today).toBeNull()
  })

  it("loads Home only once the review is finished", () => {
    start()
    expect(h.homeEnabled.at(-1)).toBe(false)
    rateCurrentGood()
    rateCurrentGood()
    expect(h.homeEnabled.at(-1)).toBe(true)
  })
})
