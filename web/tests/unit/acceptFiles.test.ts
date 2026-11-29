import { describe, expect, it } from "vitest"
import { skipReason, splitPicked } from "@/lib/scan/acceptFiles"

const f = (name: string, type: string, size = 10) => new File([new Uint8Array(size)], name, { type })

describe("acceptFiles", () => {
  it("skips what the server would refuse", () => {
    expect(skipReason(f("a.pdf", "application/pdf"))).toBeNull()
    expect(skipReason(f("a.docx", "application/msword"))).toBe("not a PDF or image")
    expect(skipReason(f("big.pdf", "application/pdf", 26 * 1024 * 1024))).toBe("over 25 MB")
  })

  it("splits a pick into usable files and the skipped ones with reasons", () => {
    const { usable, skipped } = splitPicked([f("a.pdf", "application/pdf"), f("b.docx", "x/y"), f("c.png", "image/png")])
    expect(usable.map((x) => x.name)).toEqual(["a.pdf", "c.png"])
    expect(skipped).toEqual([{ name: "b.docx", reason: "not a PDF or image" }])
  })
})
