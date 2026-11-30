import { describe, expect, it } from "vitest"
import { focusDecision } from "@/portals/teacher/papers/components/answersFocus"

describe("answer focus decisions", () => {
  it("focuses the heading when an answer opens and focus remains on its opener", () => {
    expect(focusDecision(false, true, true)).toBe("heading")
  })
  it("does not steal focus after the user moves away", () => {
    expect(focusDecision(false, true, false)).toBe("none")
  })
  it("does not move focus when stepping between answers", () => {
    expect(focusDecision(true, true, true)).toBe("none")
  })
  it("restores the opener on close only if focus was lost", () => {
    expect(focusDecision(true, false, true)).toBe("opener")
    expect(focusDecision(true, false, false)).toBe("none")
  })
  it("does nothing while the panel stays closed", () => {
    expect(focusDecision(false, false, true)).toBe("none")
  })
})
