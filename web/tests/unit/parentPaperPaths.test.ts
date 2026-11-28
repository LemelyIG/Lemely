import { describe, expect, it } from "vitest"
import { parentPaperPath } from "@/portals/parent/screens/model/parentPaths"
import { paperRows } from "@/portals/parent/screens/model/subjectModel"
import type { SubjectDetail } from "@/lib/parentTypes"

describe("parent paper links", () => {
  it("builds the child-scoped paper path", () => {
    expect(parentPaperPath("c1", "4")).toBe("/parent/children/c1/papers/4")
  })

  it("encodes the result id", () => {
    expect(parentPaperPath("c1", "a/b")).toBe("/parent/children/c1/papers/a%2Fb")
  })

  it("gives every paper row an href to its own result", () => {
    const detail = {
      childId: "c1",
      subjectName: "Physics",
      papers: [
        { paperId: "0625/32", resultId: "7", marks: "30/40", grade: "A", recordedAt: "2026-11-01T10:00:00+00:00" },
        { paperId: "0625/42", resultId: "3", marks: "20/40", grade: "C", recordedAt: "2026-10-01T10:00:00+00:00" },
      ],
    } as unknown as SubjectDetail
    const { rows } = paperRows(detail, true)
    expect(rows.map((r) => r.href)).toEqual(["/parent/children/c1/papers/7", "/parent/children/c1/papers/3"])
  })
})
