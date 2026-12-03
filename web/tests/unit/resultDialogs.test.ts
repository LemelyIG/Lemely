import { isValidElement, type ReactElement } from "react"
import { describe, expect, it, vi } from "vitest"
import { Modal } from "@/components/ui/modal"
import type { NativeFrame } from "@/lib/useNativeFrame"

/* Who may answer a confirmation for the student. Handler wiring is read off the element tree, as in
   resultPageParts.test.ts: `ConfirmModal` holds one hook (the frame), which is forced here, so calling it
   returns the `Modal` it renders and the test can press the handlers that modal was given. */
const WEB: NativeFrame = { platform: "other", phone: false, native: false }
const ANDROID: NativeFrame = { platform: "android", phone: true, native: true }
const IOS: NativeFrame = { platform: "ios", phone: true, native: true }
let frame: NativeFrame = WEB
vi.mock("@/lib/useNativeFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/useNativeFrame")>()),
  useNativeFrame: () => frame,
}))

const { ConfirmModal } = await import("@/components/ui/confirm-modal")
const { ChallengeConfirm } = await import("@/portals/student/screens/result/ChallengeConfirm")

const FRAMES: Array<[string, NativeFrame]> = [
  ["the web dialog", WEB],
  ["the Android sheet", ANDROID],
  ["the iOS action sheet", IOS],
]

type El = ReactElement<Record<string, unknown>>
const modalOf = (node: unknown): El => {
  expect(isValidElement(node)).toBe(true)
  const el = node as El
  expect(el.type).toBe(Modal)
  return el
}

function confirmProps(over: Partial<Parameters<typeof ConfirmModal>[0]> = {}) {
  return {
    open: true,
    title: "Sure about Q7?",
    confirmLabel: "Yes, challenge",
    cancelLabel: "Keep my mark",
    onConfirm: vi.fn(),
    onCancel: vi.fn(),
    ...over,
  }
}

describe("ConfirmModal: who may answer for the reader", () => {
  it.each(FRAMES)("%s: a stray Escape, scrim tap or back press cannot answer unless the caller opts in", (_name, f) => {
    frame = f
    expect(modalOf(ConfirmModal(confirmProps())).props.dismissible).toBe(false)
    expect(modalOf(ConfirmModal(confirmProps({ destructive: false }))).props.dismissible).toBe(false)
    expect(modalOf(ConfirmModal(confirmProps({ destructive: true, dismissible: false }))).props.dismissible).toBe(false)
  })

  it.each(FRAMES)("%s: opting in lets Escape, scrim and back close it, and closing is Cancel, never Confirm", (_name, f) => {
    frame = f
    const props = confirmProps({ destructive: false, dismissible: true })
    const modal = modalOf(ConfirmModal(props))
    expect(modal.props.dismissible).toBe(true)
    ;(modal.props.onClose as () => void)()
    expect(props.onCancel).toHaveBeenCalledTimes(1)
    expect(props.onConfirm).not.toHaveBeenCalled()
  })

  it("the iOS action sheet still ignores a close while the action is in flight", () => {
    frame = IOS
    const props = confirmProps({ dismissible: true, pending: true })
    ;(modalOf(ConfirmModal(props)).props.onClose as () => void)()
    expect(props.onCancel).not.toHaveBeenCalled()
  })
})

describe("ChallengeConfirm: Escape is Keep my mark", () => {
  const confirm = () => {
    const onKeep = vi.fn()
    const onSure = vi.fn()
    const tree = ChallengeConfirm({ open: true, title: "Sure about Q7?", body: "Lemely was 82% sure.", onKeep, onSure }) as El
    return { onKeep, onSure, tree }
  }

  it("asks the kit's confirm to be dismissible, for this confirmation only", () => {
    const { tree } = confirm()
    expect(tree.type).toBe(ConfirmModal)
    expect(tree.props.dismissible).toBe(true)
  })

  it.each(FRAMES)("%s: Escape, the scrim and back keep the mark, and never start a challenge", (_name, f) => {
    frame = f
    const { tree, onKeep, onSure } = confirm()
    const modal = modalOf(ConfirmModal(tree.props as Parameters<typeof ConfirmModal>[0]))
    expect(modal.props.dismissible).toBe(true)
    ;(modal.props.onClose as () => void)()
    expect(onKeep).toHaveBeenCalledTimes(1)
    expect(onSure).not.toHaveBeenCalled()
  })
})
