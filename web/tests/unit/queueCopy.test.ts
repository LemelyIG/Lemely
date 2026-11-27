import { describe, expect, it } from "vitest"
import { queueBannerText, savedAgo } from "@/lib/scan/queueCopy"

describe("queueCopy", () => {
  it("banner text", () => {
    expect(queueBannerText(0)).toBeNull()
    expect(queueBannerText(1)).toBe("1 paper waiting to send")
    expect(queueBannerText(3)).toBe("3 papers waiting to send")
  })
  it("saved ago", () => {
    const now = 10 * 60_000
    expect(savedAgo(now - 30_000, now)).toBe("saved just now")
    expect(savedAgo(now - 2 * 60_000, now)).toBe("saved 2 min ago")
    expect(savedAgo(now - 3 * 3_600_000, now + 3 * 3_600_000)).toBe("saved 6 h ago")
  })
})
