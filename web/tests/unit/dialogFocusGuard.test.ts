// @vitest-environment jsdom
import "./support/dom-setup"
import { renderHook } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogFocus } from "@/components/ui/use-dialog-focus"

/* useDialogFocus (shared by Modal and the native Popover) moves focus into the panel one frame
 * after opening. That frame must not pull focus away from a field the person already chose, or
 * their next keystrokes land on another element. */

let frames: FrameRequestCallback[] = []
const runFrames = () => {
  const due = frames
  frames = []
  for (const f of due) f(0)
}

function panelWith(...html: string[]) {
  const trigger = document.createElement("button")
  trigger.textContent = "Open"
  const panel = document.createElement("div")
  panel.innerHTML = html.join("")
  document.body.append(trigger, panel)
  trigger.focus()
  return { trigger, panel }
}

beforeEach(() => {
  frames = []
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb))
  vi.stubGlobal("cancelAnimationFrame", () => undefined)
})
afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ""
})

describe("useDialogFocus on open", () => {
  it("focuses the first field one frame after opening", () => {
    const { trigger, panel } = panelWith('<input id="a" />', '<input id="b" />')
    renderHook(() => useDialogFocus({ current: panel }, true))
    expect(document.activeElement).toBe(trigger)
    runFrames()
    expect(document.activeElement).toBe(panel.querySelector("#a"))
  })

  it("prefers the [data-autofocus] element", () => {
    const { panel } = panelWith('<input id="a" />', '<button data-autofocus id="cancel">Cancel</button>')
    renderHook(() => useDialogFocus({ current: panel }, true))
    runFrames()
    expect(document.activeElement).toBe(panel.querySelector("#cancel"))
  })

  it("leaves focus on a field the person chose before the frame ran", () => {
    const { panel } = panelWith('<input id="a" />', '<input id="b" />')
    renderHook(() => useDialogFocus({ current: panel }, true))
    const b = panel.querySelector<HTMLInputElement>("#b") as HTMLInputElement
    b.focus()
    runFrames()
    expect(document.activeElement).toBe(b)
  })

  it("still moves focus in when it is outside the panel", () => {
    const { panel } = panelWith('<input id="a" />')
    const outside = document.createElement("input")
    document.body.append(outside)
    renderHook(() => useDialogFocus({ current: panel }, true))
    outside.focus()
    runFrames()
    expect(document.activeElement).toBe(panel.querySelector("#a"))
  })

  it("returns focus to the opener on close", () => {
    const { trigger, panel } = panelWith('<input id="a" />')
    const { unmount } = renderHook(() => useDialogFocus({ current: panel }, true))
    runFrames()
    unmount()
    expect(document.activeElement).toBe(trigger)
  })
})
