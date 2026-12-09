import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement as h, isValidElement, type ReactElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { Checkbox } from "@/components/ui/checkbox"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { Sheet, SheetContent } from "@/components/ui/sheet"
import { Textarea } from "@/components/ui/textarea"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import { INITIAL_FLOW, type FlowState } from "@/portals/student/screens/result/challengeFlow"
import { winRows, type WinRow as Row } from "@/portals/student/screens/result/resultModel"

const useAnswerCrop = vi.fn()
const invalidateQueries = vi.fn()
vi.mock("@/lib/hooks/usePaperResultApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/hooks/usePaperResultApi")>()),
  useAnswerCrop: (...args: unknown[]) => useAnswerCrop(...args),
}))
vi.mock("@tanstack/react-query", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-query")>()),
  useQueryClient: () => ({ invalidateQueries }),
}))

const { AnswerCrop, AnswerCropView } = await import("@/portals/student/screens/result/AnswerCrop")
const { ChallengeConfirm } = await import("@/portals/student/screens/result/ChallengeConfirm")
const { ChallengeSheet, ChallengeSheetView } = await import("@/portals/student/screens/result/ChallengeSheet")
const { SelfReviewSheet } = await import("@/portals/student/screens/result/SelfReviewSheet")
const { WinRow } = await import("@/portals/student/screens/result/WinRow")
const { WinRowsView } = await import("@/portals/student/screens/result/WinRows")
const { SelfReviewPanel } = await import("@/portals/student/components/SelfReviewPanel")

const DIR = join(import.meta.dirname, "..", "..", "src", "portals", "student", "screens", "result")
const CSS = readFileSync(join(DIR, "result.css"), "utf8")
const html = (node: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(node)

function q(over: Partial<ResultQuestion> = {}): ResultQuestion {
  return {
    questionResultId: "qr-" + (over.questionId ?? "1"),
    questionId: "8",
    topic: "Algebra · units",
    awardedMarks: 2,
    maxMarks: 5,
    lostMarks: 3,
    confidence: 0.64,
    feedback: "Sign error in the constant",
    schemeText: null,
    hasCrop: true,
    markerScored: true,
    pendingTeacher: false,
    selfReviewable: false,
    challenge: null,
    canChallenge: true,
    challengeBlock: null,
    confirmChallenge: false,
    minReasonChars: 20,
    needsSchemeTick: false,
    ...over,
  }
}

function result(questions: ResultQuestion[], over: Partial<PaperResult> = {}): PaperResult {
  return {
    attemptId: "a1",
    viewer: "student",
    subjectCode: "0580",
    subjectName: "Mathematics",
    paperNumber: 4,
    paperVariant: 2,
    sessionLabel: "May/Jun 2025",
    awardedMarks: 61,
    maxMarks: 80,
    percentage: 76,
    grade: "B",
    boundaryEstimated: false,
    nextGrade: "A",
    marksToNextGrade: 4,
    deltaVsLast: 4,
    isFirstPaper: false,
    recordedAt: "2026-11-15T10:00:00Z",
    questions,
    challengeLimit: 3,
    challengesUsed: 0,
    reviewer: { teacherName: "Ms. Hanna", className: "10B" },
    ...over,
  } as PaperResult
}

const rowOf = (over: Partial<ResultQuestion> = {}, r: Partial<PaperResult> = {}): Row => winRows(result([q(over)], r))[0]

/* Handler wiring, read off the element tree (the pattern in resultPageParts.test.ts). These parts are plain
   functions, so calling one returns its elements without a DOM. */
type El = ReactElement<Record<string, unknown>>

const textOf = (node: unknown): string => {
  if (typeof node === "string" || typeof node === "number") return String(node)
  if (Array.isArray(node)) return node.map(textOf).join("")
  return isValidElement(node) ? textOf((node.props as { children?: unknown }).children) : ""
}

function elements(node: unknown, found: El[] = []): El[] {
  if (Array.isArray(node)) {
    for (const child of node) elements(child, found)
    return found
  }
  if (!isValidElement(node)) return found
  found.push(node as El)
  elements((node.props as { children?: unknown }).children, found)
  return found
}

const ofType = (tree: unknown, type: unknown) => elements(tree).filter((e) => e.type === type)
const labelOf = (e: El) => (typeof e.props["aria-label"] === "string" ? (e.props["aria-label"] as string) : textOf(e.props.children))

function control(tree: unknown, label: string, handler = "onClick"): El {
  const matches = elements(tree).filter((e) => typeof e.props[handler] === "function" && labelOf(e) === label)
  expect(matches, `exactly one control labelled "${label}" with ${handler}`).toHaveLength(1)
  return matches[0]
}

const press = (tree: unknown, label: string, ...args: unknown[]) => (control(tree, label).props.onClick as (...a: unknown[]) => void)(...args)
const has = (tree: unknown, label: string) => elements(tree).some((e) => typeof e.props.onClick === "function" && labelOf(e) === label)

function spies() {
  return {
    onToggle: vi.fn(),
    onChallenge: vi.fn(),
    onPractise: vi.fn(),
    onSelfReview: vi.fn(),
  }
}

beforeEach(() => {
  useAnswerCrop.mockReset()
  useAnswerCrop.mockReturnValue({ url: null, onDecodeError: vi.fn() })
  invalidateQueries.mockReset()
})

describe("WinRow", () => {
  const row = (over: Partial<ResultQuestion> = {}) => rowOf({ questionId: "8", ...over })
  const view = (r: Row, open: boolean, s = spies()) => ({
    s,
    tree: WinRow({ row: r, attemptId: "a1", open, ...s }),
  })

  it("the head shows the marks to win in mono, the title, why, and is a disclosure for the row", () => {
    const { tree } = view(row({ lostMarks: 3 }), false)
    const out = html(tree)
    expect(out).toContain("<b dir=\"ltr\">+3</b>")
    expect(out).toContain("to win")
    expect(out).toContain("Q8 · Algebra · units")
    expect(out).toContain("Sign error in the constant")
    expect(out).toMatch(/aria-expanded="false"/)
    expect(out).toContain('data-row-toggle="qr-8"')
  })

  it("pressing the head toggles the row, and nothing else", () => {
    const { tree, s } = view(row(), false)
    const head = elements(tree).find((e) => e.props["data-row-toggle"] === "qr-8")
    expect(head).toBeDefined()
    ;(head!.props.onClick as () => void)()
    expect(s.onToggle).toHaveBeenCalledTimes(1)
    for (const name of ["onChallenge", "onPractise", "onSelfReview"] as const) expect(s[name]).not.toHaveBeenCalled()
  })

  it("a closed row shows no body", () => {
    const out = html(view(row(), false).tree)
    expect(out).not.toContain("Challenge this mark")
    expect(out).not.toContain("s1-row-body")
  })

  it("an open row says so on the head and on the row", () => {
    const out = html(view(row(), true).tree)
    expect(out).toMatch(/aria-expanded="true"/)
    expect(out).toContain('data-open="true"')
  })

  it("challenge this mark hands the pressed button to onChallenge, so focus can come back to it", () => {
    const { tree, s } = view(row(), true)
    const button = { tagName: "BUTTON" }
    press(tree, "Challenge this mark", { currentTarget: button })
    expect(s.onChallenge).toHaveBeenCalledTimes(1)
    expect(s.onChallenge).toHaveBeenCalledWith(button)
    for (const name of ["onToggle", "onPractise", "onSelfReview"] as const) expect(s[name]).not.toHaveBeenCalled()
  })

  it("mark it yourself hands the pressed button to onSelfReview", () => {
    const { tree, s } = view(row({ selfReviewable: true }), true)
    const button = { tagName: "BUTTON" }
    press(tree, "Mark it yourself", { currentTarget: button })
    expect(s.onSelfReview).toHaveBeenCalledTimes(1)
    expect(s.onSelfReview).toHaveBeenCalledWith(button)
    for (const name of ["onToggle", "onChallenge", "onPractise"] as const) expect(s[name]).not.toHaveBeenCalled()
  })

  it("practise goes to onPractise, labelled with the topic family", () => {
    const { tree, s } = view(row(), true)
    press(tree, "Practise Algebra")
    expect(s.onPractise).toHaveBeenCalledTimes(1)
    for (const name of ["onToggle", "onChallenge", "onSelfReview"] as const) expect(s[name]).not.toHaveBeenCalled()
  })

  it("offers mark it yourself only when the row can be self-reviewed", () => {
    expect(has(view(row({ selfReviewable: false }), true).tree, "Mark it yourself")).toBe(false)
    expect(has(view(row({ selfReviewable: true }), true).tree, "Mark it yourself")).toBe(true)
  })

  it("offers practise only when there is a topic to practise", () => {
    expect(has(view(row({ topic: null }), true).tree, "Practise Algebra")).toBe(false)
    expect(html(view(row({ topic: null }), true).tree)).not.toContain("Practise")
  })

  it("renders the crop for the open row when it has one, with the row's own ids", () => {
    const { tree } = view(row(), true)
    const crop = ofType(tree, AnswerCrop)
    expect(crop).toHaveLength(1)
    expect(crop[0].props).toMatchObject({ attemptId: "a1", questionResultId: "qr-8", label: "Q8" })
    expect(ofType(view(row({ hasCrop: false }), true).tree, AnswerCrop)).toHaveLength(0)
  })

  it("shows the mark scheme only when the server sent it (a low-confidence row)", () => {
    const withScheme = html(view(row({ schemeText: "A1 needs the constant -4." }), true).tree)
    expect(withScheme).toContain("Mark scheme")
    expect(withScheme).toContain("A1 needs the constant -4.")
    expect(html(view(row({ schemeText: null }), true).tree)).not.toContain("Mark scheme")
  })

  const chipFor = (over: Partial<ResultQuestion>) => html(view(row({ canChallenge: false, ...over }), true).tree)

  it("says what became of a challenge, in a chip, honestly per state", () => {
    expect(chipFor({ challenge: { state: "open" } as ResultQuestion["challenge"] })).toContain("Challenge sent")
    expect(chipFor({ challenge: { state: "kept" } as ResultQuestion["challenge"] })).toContain("Mark kept")
    expect(chipFor({ challenge: { state: "changed" } as ResultQuestion["challenge"] })).toContain("Mark changed")
    expect(chipFor({ challengeBlock: "pending_teacher" })).toContain("Teacher will check this one")
    expect(chipFor({ challengeBlock: "limit" })).toContain("No challenges left")
  })

  it("a row with no challenge to offer and nothing to say shows neither a button nor a chip", () => {
    const out = chipFor({ challengeBlock: null, challenge: null })
    expect(out).not.toContain("Challenge this mark")
    expect(out).not.toContain("Challenge sent")
  })

  it("a student with no class is told to join one, without a challenge button", () => {
    const out = chipFor({ challengeBlock: "no_reviewer" })
    expect(out).toContain("Join a class so a teacher can check your challenges.")
    expect(out).not.toContain("Challenge this mark")
  })

  it("an open challenge button does not also show a status chip", () => {
    const out = html(view(row(), true).tree)
    expect(out).toContain("Challenge this mark")
    expect(out).not.toMatch(/Challenge sent|Mark kept|No challenges left/)
  })

  it("the sheet-opening buttons are hidden when printed", () => {
    const out = html(view(row({ selfReviewable: true }), true).tree)
    expect((out.match(/data-print="hide"/g) ?? []).length).toBeGreaterThanOrEqual(3)
  })
})

describe("AnswerCrop", () => {
  it("renders nothing, never a broken image, when there is no crop", () => {
    expect(AnswerCropView({ url: null, label: "Q8", onDecodeError: vi.fn() })).toBeNull()
    expect(html(h(AnswerCropView, { url: null, label: "Q8", onDecodeError: vi.fn() }))).toBe("")
  })

  it("renders the crop with an alt that names the answer", () => {
    const out = html(h(AnswerCropView, { url: "blob:x", label: "Q8", onDecodeError: vi.fn() }))
    expect(out).toContain('src="blob:x"')
    expect(out).toContain('alt="Your answer to Q8"')
  })

  it("a decode error goes to the hook so the object URL is released", () => {
    const onDecodeError = vi.fn()
    const tree = AnswerCropView({ url: "blob:x", label: "Q8", onDecodeError })
    const img = elements(tree).find((e) => e.type === "img")
    ;(img!.props.onError as () => void)()
    expect(onDecodeError).toHaveBeenCalledTimes(1)
  })

  it("asks for this answer's crop and renders it, as a button that opens the whole page", () => {
    useAnswerCrop.mockReturnValue({ url: "blob:y", onDecodeError: vi.fn() })
    const out = html(h(AnswerCrop, { attemptId: "a1", questionResultId: "qr-8", label: "Q8" }))
    expect(useAnswerCrop).toHaveBeenCalledWith("a1", "qr-8", true)
    expect(out).toContain('src="blob:y"')
    expect(out).toContain('aria-label="Your answer to Q8. Open the whole page"')
    expect(out).toContain('aria-haspopup="dialog"')
    expect(out).toContain("<button")
  })
  it("shows nothing, no dead button, when the crop did not load", () => {
    useAnswerCrop.mockReturnValue({ url: null, onDecodeError: vi.fn() })
    expect(html(h(AnswerCrop, { attemptId: "a1", questionResultId: "qr-8", label: "Q8" }))).toBe("")
  })
  it("names the owner of the answer for a parent", () => {
    useAnswerCrop.mockReturnValue({ url: "blob:y", onDecodeError: vi.fn() })
    const out = html(h(AnswerCrop, { attemptId: "a1", questionResultId: "qr-8", label: "Q8", owner: "The" }))
    expect(out).toContain('aria-label="The answer to Q8. Open the whole page"')
  })
  it("the crop button opens the viewer and the view reports a decode failure to the hook", () => {
    const onOpen = vi.fn()
    const onDecodeError = vi.fn()
    const tree = AnswerCropView({ url: "blob:x", label: "Q8", onDecodeError, onOpen }) as El
    const button = elements(tree).find((e) => e.type === "button")
    ;(button!.props.onClick as () => void)()
    expect(onOpen).toHaveBeenCalledTimes(1)
    ;(elements(tree).find((e) => e.type === "img")!.props.onError as () => void)()
    expect(onDecodeError).toHaveBeenCalledTimes(1)
  })
})

describe("ChallengeConfirm", () => {
  it("is the kit's confirm: friction before challenging a confident mark, neither action destructive", () => {
    const onKeep = vi.fn()
    const onSure = vi.fn()
    const tree = ChallengeConfirm({ open: true, title: "Sure about Q7?", body: "Lemely was 82% sure.", onKeep, onSure })
    const modal = ofType(tree, ConfirmModal)[0]
    expect(modal.props).toMatchObject({
      open: true,
      title: "Sure about Q7?",
      consequence: "Lemely was 82% sure.",
      destructive: false,
      confirmLabel: "Yes, challenge",
      cancelLabel: "Keep my mark",
    })
  })

  it("yes, challenge is onSure and keep my mark is onKeep, not swapped", () => {
    const onKeep = vi.fn()
    const onSure = vi.fn()
    const modal = ofType(ChallengeConfirm({ open: true, title: "t", body: "b", onKeep, onSure }), ConfirmModal)[0]
    ;(modal.props.onConfirm as () => void)()
    expect(onSure).toHaveBeenCalledTimes(1)
    expect(onKeep).not.toHaveBeenCalled()
    ;(modal.props.onCancel as () => void)()
    expect(onKeep).toHaveBeenCalledTimes(1)
    expect(onSure).toHaveBeenCalledTimes(1)
  })
})

describe("ChallengeSheetView", () => {
  const base = () => ({
    open: true,
    title: "Q8 · Algebra · units",
    subtitle: "Goes to Ms. Hanna (10B). 3 of 3 challenges left on this paper.",
    minChars: 20,
    needsTick: false,
    pending: false,
    error: null as string | null,
    unresolved: false,
    reason: "",
    ticked: false,
    countId: "c1",
    onReason: vi.fn(),
    onTick: vi.fn(),
    onCancel: vi.fn(),
    onSend: vi.fn(),
    onRetry: vi.fn(),
    onReturnFocus: vi.fn(),
  })
  const view = (over: Partial<ReturnType<typeof base>> = {}) => {
    const props = { ...base(), ...over }
    return { props, tree: ChallengeSheetView(props) }
  }
  const sendButton = (tree: unknown) => control(tree, "Send challenge")
  const sheet = (tree: unknown) => ofType(tree, Sheet)[0]

  it("shows the row, who it goes to and how many are left", () => {
    const out = textOf(view().tree)
    expect(out).toContain("Q8 · Algebra · units")
    expect(out).toContain("Goes to Ms. Hanna (10B). 3 of 3 challenges left on this paper.")
  })

  it("typing reports the text to the owner of the state", () => {
    const { tree, props } = view()
    const area = elements(tree).find((e) => e.type === Textarea && e.props.label === "Justification")!
    ;(area.props.onChange as (e: unknown) => void)({ target: { value: "I showed the unit" } })
    expect(props.onReason).toHaveBeenCalledTimes(1)
    expect(props.onReason).toHaveBeenCalledWith("I showed the unit")
    expect(area.props.value).toBe("")
  })

  it("send is off until the reason is long enough, trimmed", () => {
    expect(sendButton(view({ reason: "too short" }).tree).props.disabled).toBe(true)
    expect(sendButton(view({ reason: "x".repeat(19) + "   " }).tree).props.disabled).toBe(true)
    expect(sendButton(view({ reason: "x".repeat(20) }).tree).props.disabled).toBe(false)
  })

  it("a confident mark also needs the scheme tick before send turns on", () => {
    const long = "x".repeat(40)
    expect(sendButton(view({ reason: long, minChars: 40, needsTick: true, ticked: false }).tree).props.disabled).toBe(true)
    expect(sendButton(view({ reason: long, minChars: 40, needsTick: true, ticked: true }).tree).props.disabled).toBe(false)
  })

  it("the tick row exists only when a tick is needed, and ticking reports the new value", () => {
    expect(elements(view({ needsTick: false }).tree).some((e) => e.type === Checkbox)).toBe(false)
    const { tree, props } = view({ needsTick: true })
    const box = elements(tree).find((e) => e.type === Checkbox)!
    expect(box.props.label).toBe("I have compared my answer with the mark scheme.")
    ;(box.props.onChange as (e: unknown) => void)({ target: { checked: true } })
    expect(props.onTick).toHaveBeenCalledWith(true)
  })

  it("pressing send hands over the trimmed reason and the tick, once", () => {
    const { tree, props } = view({ reason: "  I showed the unit and the working  ", minChars: 20, needsTick: true, ticked: true })
    press(tree, "Send challenge")
    expect(props.onSend).toHaveBeenCalledTimes(1)
    expect(props.onSend).toHaveBeenCalledWith("I showed the unit and the working", true)
    expect(props.onCancel).not.toHaveBeenCalled()
  })

  it("cancel is cancel, and does not send", () => {
    const { tree, props } = view()
    press(tree, "Cancel")
    expect(props.onCancel).toHaveBeenCalledTimes(1)
    expect(props.onSend).not.toHaveBeenCalled()
  })

  it("closing the sheet any other way (Escape, scrim) is cancel", () => {
    const { tree, props } = view()
    ;(sheet(tree).props.onOpenChange as (next: boolean) => void)(false)
    expect(props.onCancel).toHaveBeenCalledTimes(1)
    ;(sheet(tree).props.onOpenChange as (next: boolean) => void)(true)
    expect(props.onCancel).toHaveBeenCalledTimes(1)
  })

  it("while sending: send is off and says Sending, cancel is off, and Escape does not close it", () => {
    const { tree, props } = view({ reason: "x".repeat(20), pending: true })
    const send = control(tree, "Sending…")
    expect(send.props.disabled).toBe(true)
    expect(send.props.loading).toBe(true)
    expect(control(tree, "Cancel").props.disabled).toBe(true)
    ;(sheet(tree).props.onOpenChange as (next: boolean) => void)(false)
    expect(props.onCancel).not.toHaveBeenCalled()
  })

  describe("while the send's outcome is unresolved", () => {
    const note = "Your challenge didn’t go through. Your reason is kept here. Try again when you’re ready."
    const draft = { reason: "I showed the unit and the working", unresolved: true, error: note, minChars: 20 }

    it("offers Try again and no Send; pressing it asks for a retry and is not the Send handler", () => {
      const { tree, props } = view(draft)
      expect(has(tree, "Send challenge")).toBe(false)
      press(tree, "Try again")
      expect(props.onRetry).toHaveBeenCalledTimes(1)
      expect(props.onSend).not.toHaveBeenCalled()
    })

    it("keeps the draft on screen but read-only, tick included", () => {
      const { tree } = view({ ...draft, needsTick: true, ticked: true })
      const area = elements(tree).find((e) => e.type === Textarea && e.props.label === "Justification")!
      expect(area.props.value).toBe(draft.reason)
      expect(area.props.readOnly).toBe(true)
      expect(area.props.autoFocus).toBe(false)
      const box = elements(tree).find((e) => e.type === Checkbox)!
      expect(box.props.disabled).toBe(true)
      expect(box.props.checked).toBe(true)
    })

    it("Cancel becomes Close, and Escape or the scrim still dismiss it so it can be reopened", () => {
      const { tree, props } = view(draft)
      expect(has(tree, "Cancel")).toBe(false)
      press(tree, "Close")
      expect(props.onCancel).toHaveBeenCalledTimes(1)
      ;(sheet(tree).props.onOpenChange as (next: boolean) => void)(false)
      expect(props.onCancel).toHaveBeenCalledTimes(2)
    })

    it("the message is a polite status in the amber container, not a red alert, and the char counter goes", () => {
      const { tree } = view(draft)
      expect(elements(tree).filter((e) => e.props.role === "alert")).toHaveLength(0)
      const status = elements(tree).filter((e) => e.props.role === "status")
      expect(status).toHaveLength(1)
      expect(textOf(status[0])).toBe(note)
      expect(String(status[0].props.className)).toContain("bg-tertiary-container")
      expect(String(status[0].props.className)).not.toContain("text-error")
      expect(elements(tree).some((e) => e.props.id === "c1")).toBe(false)
    })

    it("while trying again: says so, is busy, cannot be closed or dismissed", () => {
      const { tree, props } = view({ ...draft, pending: true })
      const check = control(tree, "Trying again…")
      expect(check.props.loading).toBe(true)
      expect(control(tree, "Close").props.disabled).toBe(true)
      ;(sheet(tree).props.onOpenChange as (next: boolean) => void)(false)
      expect(props.onCancel).not.toHaveBeenCalled()
    })
  })

  it("a failure is one alert inside the sheet, with the message; no error, no alert", () => {
    const message = "We couldn't reach Lemely just then. Check your connection and try again."
    const alerts = elements(view({ error: message }).tree).filter((e) => e.props.role === "alert")
    expect(alerts).toHaveLength(1)
    expect(textOf(alerts[0])).toBe(message)
    expect(elements(view().tree).filter((e) => e.props.role === "alert")).toHaveLength(0)
  })

  it("the counter reads n of min, is tied to the field, and is not a live region (no per-key announcements)", () => {
    const { tree } = view({ reason: "twelve chars" })
    const counter = elements(tree).find((e) => e.props.id === "c1")!
    expect(textOf(counter)).toBe("12/20 min")
    expect(elements(tree).find((e) => e.type === Textarea && e.props.label === "Justification")!.props["aria-describedby"]).toBe("c1")
    expect(elements(tree).filter((e) => "aria-live" in e.props)).toHaveLength(0)
    expect(textOf(elements(view({ reason: "x".repeat(50) }).tree).find((e) => e.props.id === "c1"))).toBe("50/1000")
  })

  it("the limit is shown, and send turns off one character over it and on again at it", () => {
    const counter = (reason: string) => elements(view({ reason }).tree).find((e) => e.props.id === "c1")!
    const field = (reason: string) => elements(view({ reason }).tree).find((e) => e.type === Textarea && e.props.label === "Justification")!
    const atLimit = "x".repeat(1000)
    const over = "x".repeat(1001)

    expect(sendButton(view({ reason: atLimit }).tree).props.disabled).toBe(false)
    expect(textOf(counter(atLimit))).toBe("1000/1000")
    expect(counter(atLimit).props["data-over"]).toBeUndefined()
    expect(field(atLimit).props["aria-invalid"]).toBeUndefined()

    expect(sendButton(view({ reason: over }).tree).props.disabled).toBe(true)
    expect(textOf(counter(over))).toBe("1001/1000 · 1 over")
    expect(counter(over).props["data-over"]).toBe(true)
    expect(field(over).props["aria-invalid"]).toBe(true)
  })

  it("trailing spaces do not count against the limit, because only the trimmed reason is sent", () => {
    const padded = "x".repeat(1000) + "   "
    expect(sendButton(view({ reason: padded }).tree).props.disabled).toBe(false)
    const { tree, props } = view({ reason: padded })
    press(tree, "Send challenge")
    expect(props.onSend).toHaveBeenCalledWith("x".repeat(1000), false)
  })

  it("an over-limit counter is marked in the error colour, still in the mono face", () => {
    expect(CSS).toMatch(/\.s1-count\[data-over="true"\] \{[^}]*color: var\(--color-error\)/)
  })

  it("the counter is set in the mono face", () => {
    const counter = elements(view().tree).find((e) => e.props.id === "c1")!
    expect(counter.props.className).toBe("s1-count")
    expect(CSS).toMatch(/\.s1-count \{[^}]*var\(--font-mono\)/)
  })

  it("focus goes where the owner says once the sheet has closed, and the kit's own restore is skipped", () => {
    const { tree, props } = view()
    const content = ofType(tree, SheetContent)[0]
    const event = { preventDefault: vi.fn() }
    ;(content.props.onCloseAutoFocus as (e: unknown) => void)(event)
    expect(event.preventDefault).toHaveBeenCalledTimes(1)
    expect(props.onReturnFocus).toHaveBeenCalledTimes(1)
  })

  it("is open or closed as the owner says", () => {
    expect(sheet(view({ open: true }).tree).props.open).toBe(true)
    expect(sheet(view({ open: false }).tree).props.open).toBe(false)
  })
})

describe("SelfReviewSheet", () => {
  const view = () => {
    const onClose = vi.fn()
    const onReturnFocus = vi.fn()
    const tree = SelfReviewSheet({ open: true, attemptId: "a1", questionResultId: "qr-8", title: "Q8", onClose, onReturnFocus })
    return { onClose, onReturnFocus, tree }
  }

  it("shows the unchanged self-review panel for this answer", () => {
    const { tree } = view()
    const panel = ofType(tree, SelfReviewPanel)
    expect(panel).toHaveLength(1)
    expect(panel[0].props).toMatchObject({ attemptId: "a1", questionResultId: "qr-8" })
  })

  it("closing refreshes the result (a granted self-mark moves the marks) and tells the owner", () => {
    const { tree, onClose } = view()
    ;(ofType(tree, Sheet)[0].props.onOpenChange as (next: boolean) => void)(false)
    expect(invalidateQueries).toHaveBeenCalledTimes(1)
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["attempts", "a1", "result"] })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it("opening does not refresh anything", () => {
    const { tree, onClose } = view()
    ;(ofType(tree, Sheet)[0].props.onOpenChange as (next: boolean) => void)(true)
    expect(invalidateQueries).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it("is open or closed as the owner says, and Escape or the scrim asks the owner to close it", () => {
    const closed = SelfReviewSheet({ open: false, attemptId: "a1", questionResultId: "qr-8", title: "Q8", onClose: vi.fn(), onReturnFocus: vi.fn() })
    expect(ofType(closed, Sheet)[0].props.open).toBe(false)
    expect(ofType(view().tree, Sheet)[0].props.open).toBe(true)
  })

  it("focus goes where the owner says once the sheet has closed", () => {
    const { tree, onReturnFocus } = view()
    const event = { preventDefault: vi.fn() }
    ;(ofType(tree, SheetContent)[0].props.onCloseAutoFocus as (e: unknown) => void)(event)
    expect(event.preventDefault).toHaveBeenCalledTimes(1)
    expect(onReturnFocus).toHaveBeenCalledTimes(1)
  })
})

describe("WinRowsView", () => {
  const lowQ = q({ questionId: "8", lostMarks: 3 })
  const confidentQ = q({ questionId: "7", lostMarks: 2, confirmChallenge: true, confidence: 0.82, minReasonChars: 40, needsSchemeTick: true })
  const selfQ = q({ questionId: "2", lostMarks: 1, selfReviewable: true })
  const res = result([lowQ, confidentQ, selfQ])
  const rows = winRows(res)
  const idOf = (qid: string) => rows.find((r) => r.questionId === `Q${qid}`)!.id

  const props = (over: Partial<Parameters<typeof WinRowsView>[0]> = {}) => ({
    result: res,
    rows,
    shown: rows,
    hasMore: false,
    flow: INITIAL_FLOW as FlowState,
    pending: false,
    onExpand: vi.fn(),
    onToggle: vi.fn(),
    onChallenge: vi.fn(),
    onPractise: vi.fn(),
    onSelfReview: vi.fn(),
    onKeep: vi.fn(),
    onSure: vi.fn(),
    onCancel: vi.fn(),
    onSend: vi.fn(),
    onRetry: vi.fn(),
    onSelfReviewClose: vi.fn(),
    onReturnFocus: vi.fn(),
    ...over,
  })

  it("heads the section and counts the marks to win in mono", () => {
    const out = html(h(WinRowsView, props()))
    expect(out).toMatch(/<h2[^>]*id="s1-win"[^>]*>Marks you can win<\/h2>/)
    expect(out).toContain('<span class="font-mono">19</span> marks to win back. Biggest answers first.')
  })

  it("renders one row per shown answer, each carrying whether it is open", () => {
    const tree = WinRowsView(props({ flow: { ...INITIAL_FLOW, openId: idOf("7") } }))
    const rowEls = ofType(tree, WinRow)
    expect(rowEls.map((e) => (e.props.row as Row).id)).toEqual(rows.map((r) => r.id))
    expect(rowEls.map((e) => e.props.open)).toEqual(rows.map((r) => r.id === idOf("7")))
    for (const e of rowEls) expect(e.props.attemptId).toBe("a1")
  })

  it("only the shown rows render; show all answers appears only with more to show, and expands", () => {
    const p = props({ shown: rows.slice(0, 2), hasMore: true })
    const tree = WinRowsView(p)
    expect(ofType(tree, WinRow)).toHaveLength(2)
    press(tree, "Show all answers")
    expect(p.onExpand).toHaveBeenCalledTimes(1)
    expect(has(WinRowsView(props()), "Show all answers")).toBe(false)
  })

  it("each row's handlers carry that row's id to the owner", () => {
    const p = props()
    const tree = WinRowsView(p)
    const target = ofType(tree, WinRow).find((e) => (e.props.row as Row).id === idOf("7"))!
    const button = { tagName: "BUTTON" }
    ;(target.props.onToggle as () => void)()
    expect(p.onToggle).toHaveBeenCalledWith(idOf("7"))
    ;(target.props.onChallenge as (b: unknown) => void)(button)
    expect(p.onChallenge).toHaveBeenCalledWith(idOf("7"), button)
    ;(target.props.onSelfReview as (b: unknown) => void)(button)
    expect(p.onSelfReview).toHaveBeenCalledWith(idOf("7"), button)
  })

  it("practise navigates to the row's own href, and does nothing for a row with none", () => {
    const p = props()
    const tree = WinRowsView(p)
    const withHref = ofType(tree, WinRow).find((e) => (e.props.row as Row).id === idOf("8"))!
    ;(withHref.props.onPractise as () => void)()
    expect(p.onPractise).toHaveBeenCalledWith("/student/practice/0580?topic=Algebra%20%C2%B7%20units")
    const noTopic = winRows(result([q({ questionId: "9", topic: null })]))
    const p2 = props({ rows: noTopic, shown: noTopic })
    ;(ofType(WinRowsView(p2), WinRow)[0].props.onPractise as () => void)()
    expect(p2.onPractise).not.toHaveBeenCalled()
  })

  it("no dialog is up in the starting state", () => {
    const tree = WinRowsView(props())
    expect(ofType(tree, ChallengeConfirm)).toHaveLength(0)
    expect(ofType(tree, ChallengeSheet)).toHaveLength(0)
    expect(ofType(tree, SelfReviewSheet)).toHaveLength(0)
  })

  it("the confirm asks about the confident row, with the server's confidence, and routes keep and yes", () => {
    const p = props({ flow: { ...INITIAL_FLOW, confirmId: idOf("7") } })
    const tree = WinRowsView(p)
    const confirm = ofType(tree, ChallengeConfirm)
    expect(confirm).toHaveLength(1)
    expect(confirm[0].props).toMatchObject({
      open: true,
      title: "Sure about Q7?",
      body: "Lemely was 82% sure on this one. You get 3 challenges per paper.",
    })
    ;(confirm[0].props.onSure as () => void)()
    expect(p.onSure).toHaveBeenCalledTimes(1)
    expect(p.onKeep).not.toHaveBeenCalled()
    ;(confirm[0].props.onKeep as () => void)()
    expect(p.onKeep).toHaveBeenCalledTimes(1)
  })

  it("the sheet carries the row's rules, the subtitle, the pending flag and the error", () => {
    const p = props({ flow: { ...INITIAL_FLOW, sheetId: idOf("7"), error: "Try again" }, pending: true })
    const sheet = ofType(WinRowsView(p), ChallengeSheet)
    expect(sheet).toHaveLength(1)
    expect(sheet[0].props).toMatchObject({
      open: true,
      title: "Q7 · Algebra · units",
      subtitle: "Goes to Ms. Hanna (10B). 3 of 3 challenges left on this paper.",
      minChars: 40,
      needsTick: true,
      pending: true,
      error: "Try again",
    })
  })

  it("an unresolved answer reopens its sheet with the kept draft, the status check, and routes the check with the row id", () => {
    const held = { rowId: idOf("8"), reason: "I showed the unit", ticked: true, message: "kept" }
    const p = props({ flow: { ...INITIAL_FLOW, sheetId: idOf("8"), error: "kept", unresolved: { [idOf("8")]: held } } })
    const sheet = ofType(WinRowsView(p), ChallengeSheet)[0]
    expect(sheet.props).toMatchObject({ unresolved: true, draft: { reason: "I showed the unit", ticked: true } })
    ;(sheet.props.onRetry as () => void)()
    expect(p.onRetry).toHaveBeenCalledWith(idOf("8"))
    expect(p.onSend).not.toHaveBeenCalled()
  })

  it("a fresh sheet has no draft and is not unresolved; another answer's unresolved send does not leak into it", () => {
    const other = { rowId: idOf("7"), reason: "x", ticked: false, message: "kept" }
    const p = props({ flow: { ...INITIAL_FLOW, sheetId: idOf("8"), unresolved: { [idOf("7")]: other } } })
    expect(ofType(WinRowsView(p), ChallengeSheet)[0].props).toMatchObject({ unresolved: false, draft: null })
  })

  it("the sheet routes send with the row id, cancel and the focus return to the owner", () => {
    const p = props({ flow: { ...INITIAL_FLOW, sheetId: idOf("8") } })
    const sheet = ofType(WinRowsView(p), ChallengeSheet)[0]
    ;(sheet.props.onSend as (r: string, t: boolean) => void)("because", true)
    expect(p.onSend).toHaveBeenCalledWith(idOf("8"), "because", true)
    ;(sheet.props.onCancel as () => void)()
    expect(p.onCancel).toHaveBeenCalledTimes(1)
    ;(sheet.props.onReturnFocus as () => void)()
    expect(p.onReturnFocus).toHaveBeenCalledTimes(1)
  })

  it("a sheet for a row that can no longer be challenged is not shown", () => {
    const sentRows = winRows(result([q({ questionId: "8", canChallenge: false, challenge: { state: "open" } as ResultQuestion["challenge"] })]))
    const p = props({ rows: sentRows, shown: sentRows, flow: { ...INITIAL_FLOW, sheetId: sentRows[0].id } })
    expect(ofType(WinRowsView(p), ChallengeSheet)).toHaveLength(0)
  })

  it("a dialog for a row that has gone is not shown", () => {
    const p = props({ flow: { ...INITIAL_FLOW, confirmId: "gone", sheetId: "gone", selfReviewId: "gone" } })
    const tree = WinRowsView(p)
    expect(ofType(tree, ChallengeConfirm)).toHaveLength(0)
    expect(ofType(tree, ChallengeSheet)).toHaveLength(0)
    expect(ofType(tree, SelfReviewSheet)).toHaveLength(0)
  })

  it("the self-review sheet is for the chosen row and routes close and the focus return", () => {
    const p = props({ flow: { ...INITIAL_FLOW, selfReviewId: idOf("2") } })
    const sheet = ofType(WinRowsView(p), SelfReviewSheet)
    expect(sheet).toHaveLength(1)
    expect(sheet[0].props).toMatchObject({ open: true, attemptId: "a1", questionResultId: idOf("2"), title: "Q2 · Algebra · units" })
    ;(sheet[0].props.onClose as () => void)()
    expect(p.onSelfReviewClose).toHaveBeenCalledTimes(1)
    ;(sheet[0].props.onReturnFocus as () => void)()
    expect(p.onReturnFocus).toHaveBeenCalledTimes(1)
  })
})

describe("result.css rows part", () => {
  it("has the row, the open row stepped up one rung, the mono win badge and the flush crop", () => {
    expect(CSS).toMatch(/\.s1-row \{[^}]*border-bottom: 1px solid var\(--color-outline-variant\)/)
    expect(CSS).toMatch(/\.s1-row\[data-open="true"\] \{[^}]*surface-container-low[^}]*border-radius: 20px/)
    expect(CSS).toMatch(/\.s1-win b \{[^}]*var\(--font-mono\)/)
    expect(CSS).toMatch(/\.s1-crop \{[^}]*margin-inline: -14px/)
  })

  it("every touch target on a row is at least 44px", () => {
    expect(CSS).toMatch(/\.s1-row-head \{[^}]*min-height: 76px/)
    expect(CSS).toMatch(/\.s1-row-actions \.s1-btn \{[^}]*min-height: 44px/)
  })
})
