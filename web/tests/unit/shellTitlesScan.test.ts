import { describe, expect, it } from "vitest"
import { studentPageTitle } from "@/portals/student/data"
import { resolveTrail } from "@/portals/teacher/data"

describe("shell titles for the L6 routes (B3)", () => {
  it("titles the student marking board, not Overview", () => {
    expect(studentPageTitle("/student/correct/0b6f1c3e-1111-4222-8333-444455556666")).toBe("Your paper")
  })

  it("keeps the scan entry titled as before", () => {
    expect(studentPageTitle("/student/correct")).toBe("Correct a paper")
  })

  it("titles the teacher upload screen, not Overview", () => {
    const trail = resolveTrail("/teacher/upload")
    expect(trail.at(-1)?.label).toBe("Mark papers")
    expect(trail[0]).toEqual({ label: "Overview", to: "/teacher" })
  })
})
