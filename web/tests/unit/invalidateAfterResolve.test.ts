import { QueryClient } from "@tanstack/react-query"
import { describe, expect, it } from "vitest"
import { classExamKeys } from "@/lib/classExamApi"
import { invalidateAfterResolve } from "@/lib/hooks/useTeacherApi"

describe("invalidateAfterResolve", () => {
  it("refreshes exam data for every class, since a student can sit in two of the teacher's classes", () => {
    const qc = new QueryClient()
    qc.setQueryData(classExamKeys.exam("c2", "k"), { stale: false })
    invalidateAfterResolve(qc, { studentId: "s1", classId: "c1" })
    expect(qc.getQueryState(classExamKeys.exam("c2", "k"))?.isInvalidated).toBe(true)
  })
})
