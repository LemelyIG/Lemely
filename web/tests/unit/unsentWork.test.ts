import { describe, expect, it } from "vitest"
import { hasUnsentWork } from "@/lib/marking/bulkUpload"

const none = { pages: 0, received: [], failedRows: [] }

describe("hasUnsentWork", () => {
  it("is false with nothing captured, going up or waiting for a retry", () => {
    expect(hasUnsentWork(none)).toBe(false)
  })

  it("holds while pages are captured", () => {
    expect(hasUnsentWork({ ...none, pages: 2 })).toBe(true)
  })

  it("holds while a file is still going up, but not for a file that was skipped", () => {
    expect(hasUnsentWork({ ...none, received: [{ skipped: null, state: "sending" }] })).toBe(true)
    expect(hasUnsentWork({ ...none, received: [{ skipped: "Too big", state: "failed" }] })).toBe(false)
  })

  it("holds while a failed file waits for a retry, even with nothing sending and no pages", () => {
    expect(hasUnsentWork({ ...none, received: [{ skipped: null, state: "failed" }], failedRows: [{}] })).toBe(true)
  })

  it("lets go once the retried file has succeeded or been taken off the list", () => {
    expect(hasUnsentWork({ ...none, received: [{ skipped: null, state: "done" }], failedRows: [] })).toBe(false)
  })
})
