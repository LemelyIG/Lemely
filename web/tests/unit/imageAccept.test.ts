import { describe, expect, it } from "vitest"
import { IMAGE_ACCEPT, SCAN_ACCEPT } from "@/lib/scanAccept"

describe("IMAGE_ACCEPT", () => {
  it("is the scan list without the PDF, so the Photos picker cannot return a PDF", () => {
    expect(IMAGE_ACCEPT).toBe("image/jpeg,image/png,image/tiff,image/webp,image/bmp")
    expect(IMAGE_ACCEPT).not.toContain("pdf")
    for (const type of IMAGE_ACCEPT.split(",")) expect(SCAN_ACCEPT).toContain(type)
  })
})
