import { describe, expect, it } from "vitest"
import { queueBannerText, queueFailedText, removeFailedCopy, savedAgo, signOutUnsentCopy } from "@/lib/scan/queueCopy"

describe("queueCopy", () => {
  it("banner text", () => {
    expect(queueBannerText(0)).toBeNull()
    expect(queueBannerText(1)).toBe("1 paper waiting to send")
    expect(queueBannerText(3)).toBe("3 papers waiting to send")
  })
  it("failed text", () => {
    expect(queueFailedText(0)).toBeNull()
    expect(queueFailedText(1)).toBe("1 paper couldn't send")
    expect(queueFailedText(3)).toBe("3 papers couldn't send")
  })
  it("remove confirm names what is lost, in the singular and the plural", () => {
    expect(removeFailedCopy(1)).toEqual({
      title: "Remove this paper?",
      description: "This removes the saved copy from this device.",
      cancelLabel: "Keep it",
    })
    expect(removeFailedCopy(2)).toEqual({
      title: "Remove these 2 papers?",
      description: "This removes the saved copies from this device.",
      cancelLabel: "Keep them",
    })
  })
  it("sign-out confirm says how many papers go, in the singular and the plural, without shouting", () => {
    expect(signOutUnsentCopy(1)).toEqual({ title: "Sign out?", description: "You have 1 paper not sent yet. Signing out removes it." })
    expect(signOutUnsentCopy(2)).toEqual({ title: "Sign out?", description: "You have 2 papers not sent yet. Signing out removes them." })
    expect(JSON.stringify([signOutUnsentCopy(1), signOutUnsentCopy(2)])).not.toContain("!")
  })
  it("saved ago", () => {
    const now = 10 * 60_000
    expect(savedAgo(now - 30_000, now)).toBe("saved just now")
    expect(savedAgo(now - 2 * 60_000, now)).toBe("saved 2 min ago")
    expect(savedAgo(now - 3 * 3_600_000, now + 3 * 3_600_000)).toBe("saved 6 h ago")
  })
})
