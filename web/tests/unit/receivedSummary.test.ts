import { describe, expect, it } from "vitest"
import { receivedSummary, type SummaryFile } from "@/lib/marking/receivedSummary"

const f = (state: SummaryFile["state"], skipped: string | null = null): SummaryFile => ({ state, skipped })

describe("receivedSummary", () => {
  it("counts only files that finished sending as received", () => {
    const s = receivedSummary([f("sent"), f("sent"), f("sending"), f("sending")])
    expect(s.received).toBe(2)
    expect(s.sending).toBe(2)
    expect(s.done).toBe(false)
  })
  it("says '2 of 4 files received' with no tick while files are still sending", () => {
    const s = receivedSummary([f("sent"), f("sent"), f("sending"), f("sending")])
    expect(s.headline).toBe("2 of 4 files received")
    expect(s.tone).toBe("sending")
  })
  it("says 'Sending N files' while nothing has arrived yet", () => {
    expect(receivedSummary([f("sending"), f("sending")]).headline).toBe("Sending 2 files")
    expect(receivedSummary([f("sending")]).headline).toBe("Sending 1 file")
    expect(receivedSummary([f("sending")]).tone).toBe("sending")
  })
  it("ticks green only once nothing is left to send", () => {
    const s = receivedSummary([f("sent"), f("sent"), f("sent")])
    expect(s.headline).toBe("3 files received")
    expect(s.tone).toBe("done")
    expect(receivedSummary([f("sent")]).headline).toBe("1 file received")
  })
  it("ignores skipped and failed files in the count, and they never hold the tick back", () => {
    const s = receivedSummary([f("sent"), f("failed"), f("failed", "not a PDF or image"), f("sent", "too big")])
    expect(s.received).toBe(1)
    expect(s.sending).toBe(0)
    expect(s.headline).toBe("1 file received")
    expect(s.tone).toBe("done")
  })
  it("does not count a skipped file that is still marked sending", () => {
    const s = receivedSummary([f("sent"), f("sending", "not a PDF or image")])
    expect(s.sending).toBe(0)
    expect(s.headline).toBe("1 file received")
  })
  it("says 'No files sent' when nothing arrived and nothing is going up", () => {
    const s = receivedSummary([f("failed"), f("failed", "not a PDF or image")])
    expect(s.headline).toBe("No files sent")
    expect(s.tone).toBe("none")
  })
})
