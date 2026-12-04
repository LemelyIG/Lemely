import { describe, expect, it } from "vitest"
import { parentPaperPath } from "@/portals/parent/screens/model/parentPaths"
import { paperRows } from "@/portals/parent/screens/model/subjectModel"
import type { SubjectDetail } from "@/lib/parentTypes"

describe("parent paper links", () => {
  it("builds the child-scoped paper path", () => {
    expect(parentPaperPath("c1", "9f1c")).toBe("/parent/children/c1/papers/9f1c")
  })

  it("encodes the attempt id", () => {
    expect(parentPaperPath("c1", "a/b")).toBe("/parent/children/c1/papers/a%2Fb")
  })

  it("links each paper row to its attempt's result, and leaves a row with no attempt unlinked", () => {
    const detail = {
      childId: "c1",
      subjectName: "Physics",
      papers: [
        { paperId: "0625/32", attemptId: "att-7", marks: "30/40", grade: "A", recordedAt: "2026-11-01T10:00:00+00:00" },
        { paperId: "0625/42", attemptId: null, marks: "20/40", grade: "C", recordedAt: "2026-10-01T10:00:00+00:00" },
        { paperId: "0625/22", attemptId: "att-0", marks: "18/40", grade: "D", recordedAt: "2026-09-01T10:00:00+00:00" },
      ],
    } as unknown as SubjectDetail
    const { rows } = paperRows(detail, true)
    expect(rows.map((r) => r.href)).toEqual(["/parent/children/c1/papers/att-7", undefined, "/parent/children/c1/papers/att-0"])
  })
})
