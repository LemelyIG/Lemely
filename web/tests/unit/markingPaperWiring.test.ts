import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

const read = (p: string) => readFileSync(join(import.meta.dirname, "..", "..", "src", p), "utf8")
const board = read("portals/student/screens/MarkingPaper.tsx")
const correct = read("portals/student/screens/CorrectPaper.tsx")

describe("MarkingPaper run controls", () => {
  it("clears a stale failed progress before it starts again", () => {
    const start = board.slice(board.indexOf("async function startRun"))
    expect(start.slice(0, start.indexOf("try {"))).toContain("live.retry()")
  })

  it("sends Add page, Upload mark scheme and Change paper to a fresh flow", () => {
    expect(board.match(/navigate\("\/student\/correct", \{ state: \{ fresh: true \} \}\)/g)).toHaveLength(3)
  })
})

describe("CorrectPaper", () => {
  it("does not bounce back to the board when it was opened fresh", () => {
    const effect = correct.slice(correct.indexOf("K34"), correct.indexOf("K20"))
    expect(effect).toContain("fresh")
  })
})

describe("CorrectPaper reload guard and offline save", () => {
  it("treats an offline-saved paper as safe", () => {
    expect(correct).toMatch(/const unsent = .*flow\.step !== "saved_offline"/)
  })
  it("guards the in-flight send and survives a failed queue write", () => {
    expect(correct).toMatch(/flow\.step === "sending"/)
    expect(correct.slice(correct.indexOf("await enqueueUpload") - 40, correct.indexOf("await enqueueUpload") + 400)).toContain("catch")
  })
  it("passes the picked scheme straight to sendPaper and never queues a re-send", () => {
    expect(correct).toContain("sendPaper({ scheme: f })")
    expect(correct).toMatch(/!resend && ownerId && shouldQueueUpload/)
  })
})

describe("MarkPapers", () => {
  const mark = read("portals/teacher/screens/upload/MarkPapers.tsx")
  it("guards reload while an upload is in flight, off once it is done", () => {
    expect(mark).toMatch(/const uploading = received\.some\(\(f\) => !f\.skipped && f\.state === "sending"\)/)
  })
  it("keeps the drop zone and appends to what was received", () => {
    expect(mark).toContain("setReceived((r) => [...r, ...entries")
    expect(mark).not.toMatch(/received\.length === 0 \?\s*\n?\s*<DropZone/)
  })
})
