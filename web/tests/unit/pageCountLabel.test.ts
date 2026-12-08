import { describe, expect, it } from "vitest"
import { missingPageCount, pagesCountLabel } from "@/lib/marking/viewModel"

describe("pagesCountLabel", () => {
  it("says the plain count until the paper is detected", () => {
    expect(pagesCountLabel(6, null)).toBe("6 pages")
    expect(pagesCountLabel(1, null)).toBe("1 page")
  })
  it("says 6 of 16 once the detected paper's page count is known and the scan is short", () => {
    expect(pagesCountLabel(6, 16)).toBe("6 of 16")
  })
  it("says the plain count when the scan is complete or longer than expected", () => {
    expect(pagesCountLabel(16, 16)).toBe("16 pages")
    expect(pagesCountLabel(18, 16)).toBe("18 pages")
  })
})

describe("missingPageCount", () => {
  it("is how many pages the scan lacks, never negative, and zero when unknown", () => {
    expect(missingPageCount(6, 16)).toBe(10)
    expect(missingPageCount(16, 16)).toBe(0)
    expect(missingPageCount(18, 16)).toBe(0)
    expect(missingPageCount(6, null)).toBe(0)
  })
})
