import { describe, expect, it } from "vitest"
import { keepTogether } from "@/portals/student/screens/practice/run/keepTogether"

describe("keepTogether", () => {
  it("glues a number to its unit", () => {
    expect(keepTogether("60 m in 5 s.")).toBe("60\u00A0m in 5\u00A0s.")
  })
  it("leaves ordinary words alone", () => {
    expect(keepTogether("2 marks, 3 more and 4 seconds")).toBe("2 marks, 3 more and 4 seconds")
  })
  it("keeps best combo together", () => {
    expect(keepTogether(" on X · best combo ×2")).toBe(" on X · best\u00A0combo\u00A0×2")
  })
})
