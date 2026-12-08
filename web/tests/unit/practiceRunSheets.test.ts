// @vitest-environment happy-dom
import { act, createElement as h } from "react"
import { createRoot } from "react-dom/client"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { BlankSheet, LeaveSheet } from "@/portals/student/screens/practice/run/RunSheets"
import { OfflineBanner } from "@/portals/student/screens/practice/run/RunStates"
import type { PracticeRun } from "@/lib/practiceRunTypes"
import { initialRunState } from "@/portals/student/screens/practice/run/practiceRunModel"

const noop = () => {}

describe("OfflineBanner", () => {
  it("says answers are saved and send on reconnect, with no mention of checking", () => {
    const out = renderToStaticMarkup(h(OfflineBanner))
    expect(out).toContain('role="status"')
    expect(out).toContain("send when you&#x27;re back")
    expect(out.toLowerCase()).not.toContain("check")
  })
})

describe("LeaveSheet", () => {
  it("keeps the leave copy and both actions", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
    const host = document.body.appendChild(document.createElement("div"))
    const root = createRoot(host)
    const onKeepGoing = vi.fn()
    const onLeave = vi.fn()
    try {
      await act(async () => root.render(h(LeaveSheet, { open: true, position: 3, onKeepGoing, onLeave })))
      const dialog = document.body.querySelector('[role="dialog"]')
      expect(dialog?.textContent).toContain("Pick up at question 3")
      const actions = [...dialog!.querySelectorAll("button")]
      expect(actions.map((button) => button.textContent)).toEqual(["Keep going", "Leave for now"])
      await act(async () => { actions[1].click() })
      expect(onLeave).toHaveBeenCalledOnce()
    } finally {
      await act(async () => root.unmount())
      host.remove()
      vi.unstubAllGlobals()
    }
  })
})

describe("BlankSheet", () => {
  it.each([true, false])("shows the portal dialog only when blank = %s", async (blank) => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
    const host = document.body.appendChild(document.createElement("div"))
    const root = createRoot(host)
    const run = { questions: [{ questionRef: "q1", position: 1, answerText: blank ? null : "answer", workingText: null }] } as PracticeRun
    const onGoTo = vi.fn()
    const onFinish = vi.fn()
    try {
      await act(async () => root.render(h(BlankSheet, { open: true, run, state: initialRunState(run, null), onGoTo, onFinish, onClose: noop, submitting: false })))
      const dialog = document.body.querySelector('[role="dialog"]')
      if (!blank) {
        expect(dialog).toBeNull()
        return
      }
      expect(dialog).not.toBeNull()
      const actions = [...dialog!.querySelectorAll("button")]
      expect(actions.map((button) => button.textContent)).toEqual(["Go to question 1", "Finish anyway"])
      await act(async () => { actions[0].click(); actions[1].click() })
      expect(onGoTo).toHaveBeenCalledOnce()
      expect(onFinish).toHaveBeenCalledOnce()
    } finally {
      await act(async () => root.unmount())
      host.remove()
      vi.unstubAllGlobals()
    }
  })
})
