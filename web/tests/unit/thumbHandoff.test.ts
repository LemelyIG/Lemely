import { afterEach, describe, expect, it } from "vitest"
import { isStashed, peekThumbs, stashThumbs, takeThumbs } from "@/lib/scan/thumbHandoff"

afterEach(() => { takeThumbs("a"); takeThumbs("b") })

describe("thumbHandoff", () => {
  it("hands the thumbnails over once, by paper", () => {
    stashThumbs("a", ["blob:1", null, "blob:3"])
    expect(takeThumbs("b")).toEqual([])
    expect(takeThumbs("a")).toEqual(["blob:1", null, "blob:3"])
    expect(takeThumbs("a")).toEqual([])
  })

  it("lets a screen read them without taking them, for a render that runs twice", () => {
    stashThumbs("a", ["blob:1"])
    expect(peekThumbs("a")).toEqual(["blob:1"])
    expect(peekThumbs("a")).toEqual(["blob:1"])
    expect(takeThumbs("a")).toEqual(["blob:1"])
  })

  it("says whose a url is while it waits, so the old screen does not free it", () => {
    stashThumbs("a", ["blob:1", null])
    expect(isStashed("blob:1")).toBe(true)
    expect(isStashed("blob:other")).toBe(false)
    takeThumbs("a")
    expect(isStashed("blob:1")).toBe(false)
  })
})
