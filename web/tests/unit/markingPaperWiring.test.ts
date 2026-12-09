import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

const read = (p: string) => readFileSync(join(import.meta.dirname, "..", "..", "src", p), "utf8")
const board = read("portals/student/screens/MarkingPaper.tsx")
const correct = read("portals/student/screens/CorrectPaper.tsx")

describe("MarkingPaper run controls", () => {
  it("starts a run through driveRun, which owns the retry race (see runDriver.test.ts)", () => {
    const start = board.slice(board.indexOf("async function startRun"))
    expect(start.slice(0, start.indexOf("try {"))).not.toContain("live.retry()")
    expect(start).toContain("driveRun({")
    expect(start).toContain("restartFollower: live.retry")
  })

  it("starts the run for the account that opened the board, so another sign-in cannot be marked into", () => {
    const start = board.slice(board.indexOf("async function startRun"))
    expect(start).toContain("const ownerId = getSession()?.userId")
    expect(start).toContain("frames: runCorrection(paperId, ownerId)")
    expect(start.indexOf("const ownerId")).toBeLessThan(start.indexOf("driveRun({"))
  })

  it("downloads the PDF under the name the server gave it, not a fixed one", () => {
    expect(board).toContain("const pdf = await fetchMarkingPdf(paperId)")
    expect(board).toContain('downloadUrl(pdf.url, pdf.filename ?? "scan.pdf")')
    expect(correct).toContain("const pdf = await fetchMarkingPdf(flow.paperId)")
    expect(correct).toContain('downloadUrl(pdf.url, pdf.filename ?? "scan.pdf")')
  })

  it("opens a finished run's result by its attempt id; the upload id is not a result address", () => {
    const effect = board.slice(board.indexOf("K36"), board.indexOf("const active"))
    expect(effect).toContain("navigate(finishedRunPath(live.progress), { replace: true })")
    expect(board).not.toContain("navigate(`/student/result/${paperId}`")
    expect(board).toContain("navigate(`/student/result/${outcome.frame.attempt_id ?? paperId}`")
  })

  it("sends Add page, Change paper and Scan a new paper to a fresh flow (Upload mark scheme attaches in place)", () => {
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
  it("does not detect for an unverified email, which the server refuses", () => {
    expect(correct).toContain("if (emailVerified) detectPaper.mutate(paperId")
  })
  it("holds Yes, mark it while the mark scheme upload is in flight (see confirmControl.test.ts)", () => {
    expect(correct).toContain("schemePending={attachScheme.isPending}")
  })
  it("attaches a scheme picked on Check to the existing upload instead of re-sending the scan (I5)", () => {
    expect(correct).toContain("attachScheme.mutate({ paperId: flow.paperId, file: f }")
    expect(correct).not.toContain("sendPaper({")
    expect(correct).not.toContain("resend")
  })
})

describe("MarkPapers", () => {
  const mark = read("portals/teacher/screens/upload/MarkPapers.tsx")
  it("guards reload while pages, sending files or failed rows are unsent, off once none are (decided in hasUnsentWork)", () => {
    expect(mark).toContain("const unsent = hasUnsentWork({ pages: capture.pages.length, received, failedRows })")
    expect(mark).toMatch(/setHasUnsubmittedScan\(unsent\)/)
  })
  it("sends each upload for the account that began it, read before anything leaves, and keeps it for a retry", () => {
    expect(mark).toContain("const ownerId = getSession()?.userId")
    expect(mark).toContain("ownerId: i.ownerId ?? ownerId")
    expect(mark).toContain("ownerId: f.ownerId")
  })
  it("keeps the drop zone and appends to what was received", () => {
    expect(mark).toContain("setReceived((r) => [...r, ...entries")
    expect(mark).not.toMatch(/received\.length === 0 \?\s*\n?\s*<DropZone/)
  })
})
