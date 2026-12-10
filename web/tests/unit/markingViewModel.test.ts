import { describe, expect, it } from "vitest"
import {
  binnyFor,
  etaLabel,
  finishedRunPath,
  footerFor,
  groupTiles,
  joinList,
  missingAlert,
  recentRowFromUpload,
  resultsPath,
  selectMarkingView,
  stoppedCopy,
  subtitleFor,
  tileGroupKey,
  tileStateFor,
} from "@/lib/marking/viewModel"
import type { MarkingProgress, RecentUpload, TileQuestion } from "@/lib/markingTypes"

const prog = (over: Partial<MarkingProgress> = {}): MarkingProgress => ({
  paperId: "p", status: "processing", stage: "mark", lost: false, questions: [], done: 0, total: null,
  etaSeconds: null, paper: null, error: null, missingPages: [], ...over,
})
const q = (id: string, state: TileQuestion["state"], blank?: boolean | null): TileQuestion => ({ id, state, blank })

describe("tileStateFor (L12 interface)", () => {
  it("maps each state; blank only from the flag", () => {
    expect(tileStateFor(q("1", "done"), { isCurrent: false })).toBe("done")
    expect(tileStateFor(q("1", "done", true), { isCurrent: false })).toBe("blank")
    expect(tileStateFor(q("1", "done", null), { isCurrent: false })).toBe("done")
    expect(tileStateFor(q("1", "waiting"), { isCurrent: true })).toBe("now")
    expect(tileStateFor(q("1", "waiting"), { isCurrent: false })).toBe("waiting")
    expect(tileStateFor(q("1", "missing"), { isCurrent: true })).toBe("missing")
    expect(tileStateFor(q("1", "stopped"), { isCurrent: false })).toBe("stopped")
  })
})

describe("groupTiles", () => {
  it("groups leaf ids under their question number", () => {
    expect(tileGroupKey("4(a)(ii)")).toBe("4")
    expect(tileGroupKey("12b")).toBe("12")
    expect(tileGroupKey("A")).toBe("A")
  })

  it("labels, notes and the single now tile", () => {
    const tiles = groupTiles(
      [q("1", "done"), q("2a", "done"), q("2b", "waiting"), q("3", "waiting"), q("6", "done", true), q("9", "missing")],
      { running: true },
    )
    expect(tiles.map((t) => [t.label, t.state, t.note])).toEqual([
      ["Q1", "done", null],
      ["Q2", "now", "Marking"],
      ["Q3", "waiting", null],
      ["Q6", "blank", "Blank"],
      ["Q9", "missing", "Page missing"],
    ])
  })

  it("a group is blank only when every part is blank", () => {
    expect(groupTiles([q("5a", "done", true), q("5b", "done")], { running: false })[0].state).toBe("done")
    expect(groupTiles([q("5a", "done", true), q("5b", "done", true)], { running: false })[0].state).toBe("blank")
  })

  it("no now tile when not running", () => {
    expect(groupTiles([q("1", "waiting")], { running: false })[0].state).toBe("waiting")
  })
})

describe("copy helpers", () => {
  it("eta", () => {
    expect(etaLabel(null)).toBeNull()
    expect(etaLabel(40)).toBe("under a minute left")
    expect(etaLabel(120)).toBe("about 2 min left")
    expect(etaLabel(121)).toBe("about 3 min left")
  })
  it("joinList", () => {
    expect(joinList(["Q9"])).toBe("Q9")
    expect(joinList(["Q9", "Q10"])).toBe("Q9 and Q10")
    expect(joinList(["Q9", "Q10", "Q11"])).toBe("Q9, Q10 and Q11")
  })
  it("missing alert", () => {
    const tiles = groupTiles([q("9", "missing")], { running: false })
    expect(missingAlert(prog({ missingPages: [9] }), tiles)).toBe("Page 9 is missing, so Q9 can’t be marked.")
    expect(missingAlert(prog({ missingPages: [9, 10] }), tiles)).toBe("Pages 9 and 10 are missing, so Q9 can’t be marked.")
    expect(missingAlert(prog(), groupTiles([q("1", "done")], { running: false }))).toBeNull()
  })
  it("stopped copy", () => {
    expect(stoppedCopy(true)).toEqual({ action: "Start marking again", note: "Your scan is already sent. Starting again re-marks the same file." })
    expect(stoppedCopy(false)).toEqual({ action: "Try again", note: "Nothing was sent, so trying again sends the file fresh." })
  })
  it("subtitle", () => {
    const paper = { subjectCode: "0580", subjectName: "Mathematics", paperNumber: 4, variant: 2, sessionMonth: "May/June", sessionYear: 2025, code: "0580/42" }
    expect(subtitleFor(prog({ paper }), "16 pages")).toBe("0580/42 · Paper 4")
    expect(subtitleFor(undefined, "16 pages")).toBe("16 pages")
  })
})

describe("selectMarkingView", () => {
  const base = { local: null, progress: undefined, progressError: false, cameBack: false }
  it("sending with and without a total", () => {
    const v = selectMarkingView({ ...base, local: { phase: "sending", loaded: 4_100_000, total: 6_600_000, pages: 16 } })
    expect(v).toEqual({ kind: "sending", big: "62", unit: "%", detail: "sending 16 pages · 4.1 of 6.6 MB", fraction: 4_100_000 / 6_600_000 })
    const w = selectMarkingView({ ...base, local: { phase: "sending", loaded: 1_000_000, total: undefined, pages: null } })
    expect(w).toMatchObject({ kind: "sending", big: "1.0", unit: "MB", fraction: null })
  })
  it("says one page, not 1 pages", () => {
    const withTotal = selectMarkingView({ ...base, local: { phase: "sending", loaded: 1_000_000, total: 2_000_000, pages: 1 } })
    expect(withTotal).toMatchObject({ detail: "sending 1 page · 1.0 of 2.0 MB" })
    const noTotal = selectMarkingView({ ...base, local: { phase: "sending", loaded: 1_000_000, total: undefined, pages: 1 } })
    expect(noTotal).toMatchObject({ detail: "sending 1 page" })
  })
  it("offline, send failed, status error, loading", () => {
    expect(selectMarkingView({ ...base, local: { phase: "saved_offline", savedAt: 1, pages: 16, title: "Mathematics · 0580/42" } }).kind).toBe("saved_offline")
    expect(selectMarkingView({ ...base, local: { phase: "send_failed", message: "x" } })).toEqual({ kind: "stopped", sent: false, tiles: [], message: "x" })
    expect(selectMarkingView({ ...base, progressError: true }).kind).toBe("status_error")
    expect(selectMarkingView(base).kind).toBe("loading")
  })
  it("server states", () => {
    expect(selectMarkingView({ ...base, progress: prog({ status: "complete" }) }).kind).toBe("complete")
    expect(selectMarkingView({ ...base, progress: prog({ status: "failed", stage: "no_scheme" }) }).kind).toBe("no_scheme")
    expect(selectMarkingView({ ...base, progress: prog({ status: "processing", stage: "refused", error: "Not marked here." }) })).toEqual({ kind: "refused", message: "Not marked here." })
    expect(selectMarkingView({ ...base, progress: prog({ status: "failed", stage: "refused", error: "Lemely marks theory and multiple-choice papers; practical tests are assessed in the lab." }) })).toEqual({ kind: "refused", message: "Lemely marks theory and multiple-choice papers; practical tests are assessed in the lab." })
    expect(selectMarkingView({ ...base, progress: prog({ status: "failed", questions: [q("1", "done"), q("2", "stopped")] }) })).toMatchObject({ kind: "stopped", sent: true })
    expect(selectMarkingView({ ...base, progress: prog({ lost: true }) })).toMatchObject({ kind: "stopped", sent: true })
    expect(selectMarkingView({ ...base, progress: prog({ stage: "queued" }) }).kind).toBe("next_in_line")
    expect(selectMarkingView({ ...base, progress: prog({ stage: "extract" }), cameBack: true }).kind).toBe("came_back")
    expect(selectMarkingView({ ...base, progress: prog({ stage: "extract" }) }).kind).toBe("reading")
  })
  it("shows Try again when polling fails after a snapshot, but keeps finished results", () => {
    const failed = { ...base, progressError: true }
    expect(selectMarkingView({ ...failed, progress: prog({ questions: [q("1", "done"), q("2", "waiting")] }) }).kind).toBe("status_error")
    expect(selectMarkingView({ ...failed, progress: prog({ stage: "queued" }) }).kind).toBe("status_error")
    expect(selectMarkingView({ ...failed, progress: prog({ stage: "extract" }) }).kind).toBe("status_error")
    expect(selectMarkingView({ ...failed, progress: prog({ status: "complete" }) }).kind).toBe("complete")
    expect(selectMarkingView({ ...failed, progress: prog({ status: "failed", questions: [q("1", "done")] }) }).kind).toBe("stopped")
    expect(selectMarkingView({ ...failed, progress: prog({ status: "failed", stage: "no_scheme" }) }).kind).toBe("no_scheme")
    expect(selectMarkingView({ ...failed, local: { phase: "sending", loaded: 1, total: 2, pages: null }, progress: prog() }).kind).toBe("sending")
  })
  it("marking counts tiles, not leaves", () => {
    const v = selectMarkingView({
      ...base,
      progress: prog({ questions: [q("1", "done"), q("2a", "done"), q("2b", "waiting"), q("3", "waiting")], etaSeconds: 90 }),
    })
    expect(v).toMatchObject({ kind: "marking", done: 1, total: 3, eta: "about 2 min left", alert: null })
  })
})

describe("binny and footer", () => {
  it("student only, calm moods", () => {
    expect(binnyFor({ kind: "next_in_line" }, "student")).toEqual({ mood: "happy", motion: "idle" })
    expect(binnyFor({ kind: "reading" }, "student")).toEqual({ mood: "thinking", motion: "idle" })
    expect(binnyFor({ kind: "next_in_line" }, "teacher")).toBeNull()
    expect(binnyFor({ kind: "stopped", sent: true, tiles: [], message: null }, "student")).toBeNull()
  })
  it("footer", () => {
    expect(footerFor({ kind: "sending", big: "1", unit: "%", detail: "", fraction: 0 })).toBe("Keep Lemely open until sending finishes.")
    expect(footerFor({ kind: "next_in_line" })).toBe("Safe to leave. We’ll let you know when it’s ready.")
    expect(footerFor({ kind: "no_scheme" })).toBeNull()
    expect(footerFor({ kind: "refused", message: null })).toBeNull()
  })
})

describe("recentRowFromUpload", () => {
  const now = new Date("2026-11-15T12:00:00Z")
  const up = (over: Partial<RecentUpload>): RecentUpload => ({
    paperId: "p", title: "Layla Hassan", code: "0580/42", uploadedAt: "2026-11-15T11:58:00Z", papers: 1,
    kind: "queued", done: null, total: null, toReview: null, namesNeedYou: null, ...over,
  })
  it("maps every kind", () => {
    expect(recentRowFromUpload(up({ kind: "marking", done: 17, total: 28 }), now)).toMatchObject({
      title: "Layla Hassan · 0580/42", sub: "1 paper · uploaded 2 min ago", status: { text: "Marking 17 of 28", tone: "muted", bar: 17 / 28 }, action: null,
    })
    // Open goes to the paper's results. With none, it would land on the review queue, which is not a view of this paper (decision 9): no Open.
    expect(recentRowFromUpload(up({ kind: "marked", toReview: 2 }), now)).toMatchObject({ status: { text: "Marked · 2 to review", tone: "ok" }, action: null })
    const results = { kind: "student_paper" as const, classId: null, examKey: null, studentId: "s1", attemptId: "a1" }
    expect(recentRowFromUpload(up({ kind: "marked", toReview: 2, results }), now)).toMatchObject({ action: { kind: "open", label: "Open" }, openTo: "/teacher/students/s1/papers/a1" })
    expect(recentRowFromUpload(up({ kind: "marked", toReview: 0 }), now).status.text).toBe("Marked")
    expect(recentRowFromUpload(up({ kind: "stopped" }), now)).toMatchObject({ status: { text: "Marking stopped", tone: "bad" }, action: { kind: "regrade", label: "Start again" } })
    expect(recentRowFromUpload(up({ kind: "no_scheme" }), now)).toMatchObject({ status: { text: "No mark scheme", tone: "bad" }, action: { kind: "add_scheme", label: "Add scheme" } })
    expect(recentRowFromUpload(up({ kind: "refused" }), now)).toMatchObject({ status: { text: "Not marked", tone: "muted" }, action: null })
    expect(recentRowFromUpload(up({ kind: "queued" }), now).status.text).toBe("Next in line")
    expect(recentRowFromUpload(up({ namesNeedYou: 3 }), now)).toMatchObject({ status: { text: "3 names need you", tone: "chip" }, action: { kind: "names", label: "Check names" } })
    expect(recentRowFromUpload(up({ namesNeedYou: 1 }), now).status.text).toBe("1 name needs you")
    expect(recentRowFromUpload(up({}), now).sub).not.toContain(" by ")
    expect(recentRowFromUpload(up({ uploaderName: "Ms Haddad" }), now).sub).toMatch(/ · by Ms Haddad$/)
    expect(recentRowFromUpload(up({ uploadedAt: "2026-11-15T11:00:00Z" }), now).sub).toBe("1 paper · uploaded 1 h ago")
  })
})

describe("resultsPath", () => {
  it("sends a class set to the class exam page", () => {
    expect(resultsPath({ kind: "class_exam", classId: "c 1", examKey: "0580:2024:m", studentId: null, attemptId: null })).toBe("/teacher/classes/c%201/papers/0580%3A2024%3Am")
  })
  it("sends a single student upload to that student's paper", () => {
    expect(resultsPath({ kind: "student_paper", classId: null, examKey: null, studentId: "s1", attemptId: "a1" })).toBe("/teacher/students/s1/papers/a1")
  })
  it("falls back to the review queue when there is no link", () => {
    expect(resultsPath(null)).toBe("/teacher/review")
    expect(resultsPath(undefined)).toBe("/teacher/review")
    expect(resultsPath({ kind: "class_exam", classId: null, examKey: null, studentId: null, attemptId: null })).toBe("/teacher/review")
  })
  it("rides on the marked row", () => {
    const results = { kind: "student_paper" as const, classId: null, examKey: null, studentId: "s1", attemptId: "a1" }
    const row = recentRowFromUpload({ paperId: "p", title: "t", code: null, uploadedAt: "2026-11-15T11:58:00Z", papers: 1, kind: "marked", done: null, total: null, toReview: 0, namesNeedYou: null, results })
    expect(row.openTo).toBe("/teacher/students/s1/papers/a1")
    const unlinked = recentRowFromUpload({ paperId: "p", title: "t", code: null, uploadedAt: "2026-11-15T11:58:00Z", papers: 1, kind: "marked", done: null, total: null, toReview: 0, namesNeedYou: null })
    expect(unlinked.action).toBeNull()
    expect(unlinked.openTo).toBeUndefined()
  })
})

describe("finishedRunPath (a followed run that finished opens its result)", () => {
  it("opens by the attempt id, never by the upload id the board holds", () => {
    const done = prog({ paperId: "upload-1", status: "complete", attemptId: "attempt-9" })
    expect(finishedRunPath(done)).toBe("/student/result/attempt-9")
    expect(finishedRunPath(done)).not.toContain("upload-1")
  })
  it("goes home when no attempt is named, instead of opening an address that 404s", () => {
    expect(finishedRunPath(prog({ status: "complete" }))).toBe("/student")
    expect(finishedRunPath(prog({ status: "complete", attemptId: null }))).toBe("/student")
    expect(finishedRunPath(undefined)).toBe("/student")
  })
})
