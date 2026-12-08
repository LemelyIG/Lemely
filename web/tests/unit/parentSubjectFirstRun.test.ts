import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import { firstRunBasis, firstRunSteps, isFirstRunError, subjectState } from "@/portals/parent/screens/model/subjectModel"

/** The body lemely/web/routers/parent.py sends: `HTTPException(404, detail="No papers for subject {code}")`, which request() turns into message + detail. */
const noPapers = (code = "0625") => new ApiError(404, `No papers for subject ${code}`, `No papers for subject ${code}`)

describe("subject first-run state", () => {
  it("is reached by the real 404 body the backend sends", () => {
    expect(isFirstRunError(noPapers())).toBe(true)
  })

  it("is not reached by an unrelated 404 or a 500", () => {
    expect(isFirstRunError(new ApiError(404, "Unknown child: x", "Unknown child: x"))).toBe(false)
    expect(isFirstRunError(new ApiError(500, "No papers for subject 0625", "No papers for subject 0625"))).toBe(false)
    expect(isFirstRunError(new Error("No papers for subject 0625"))).toBe(false)
  })

  it("the screen's state machine routes the real 404 to first-run, naming the child and subject", () => {
    const state = subjectState({ status: "error", error: noPapers() }, { childName: "Sara", childKnown: true, subjectName: "Physics" })
    expect(state).toEqual({ kind: "first-run", childName: "Sara", subjectName: "Physics" })
  })

  it("has the mock's three steps and a basis line naming the subject and child", () => {
    expect(firstRunSteps("Physics", "Sara")).toHaveLength(3)
    expect(firstRunBasis("Physics", "Sara")).toContain("Physics")
    expect(firstRunBasis("Physics", "Sara")).toContain("Sara")
  })
})
