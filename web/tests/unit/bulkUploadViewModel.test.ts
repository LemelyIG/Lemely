import { describe, expect, it, vi } from "vitest"
import { batchesBeingSent, isBatchClosed, retryPlan, runBulkUpload, type FailedUpload } from "@/lib/marking/bulkUpload"
import { choiceProblem, chooseStudent, optimisticLink, patchBatchLink, patchRecentLink } from "@/lib/marking/linkChoice"
import {
  holdRelease,
  linkLine,
  linkLineText,
  movedToast,
  openTarget,
  recentRowFromUpload,
  releaseConfirmCopy,
  type RecentRow,
} from "@/lib/marking/viewModel"
import type { Batch, PaperLink, RecentUpload, RecentUploadList, StudentOption, StudentOptions } from "@/lib/markingTypes"

const AMIRA = { studentId: "s-amira", displayName: "Amira Hassan" }
const link = (state: PaperLink["state"], student: PaperLink["student"] = null): PaperLink => ({ state, student })

describe("linkLine", () => {
  it("says what is happening while the name is read, with nothing to press", () => {
    expect(linkLine(link("reading"))).toMatchObject({ text: "Finding the student’s name…", actions: [] })
  })
  it("shows who the paper is marked as, with a change action, for auto and confirmed", () => {
    for (const state of ["auto", "confirmed"] as const) {
      const line = linkLine(link(state, AMIRA))
      expect(line).toMatchObject({ text: "Marked as Amira Hassan", actions: [{ kind: "change", label: "change" }] })
      expect(linkLineText(line!)).toBe("Marked as Amira Hassan · change")
    }
  })
  it("asks who a weak match is for, and says the best guess comes first", () => {
    expect(linkLine(link("weak"))).toMatchObject({
      text: "Who is this paper for?",
      hint: "Our best guess is first.",
      actions: [{ kind: "choose", label: "Choose student" }],
    })
  })
  it("says a name could not be read", () => {
    expect(linkLine(link("no_name"))).toMatchObject({ text: "We couldn’t read a name on this paper.", actions: [{ kind: "choose", label: "Choose student" }] })
  })
  it("says a name is not in the teacher's classes, and offers to leave it unlinked", () => {
    expect(linkLine(link("no_match"))).toMatchObject({
      text: "This name isn’t in your classes.",
      actions: [{ kind: "choose", label: "Choose student" }, { kind: "leave_unlinked", label: "Leave it unlinked" }],
    })
  })
  it("sends a teacher with no classes to add one, and says marking carries on", () => {
    expect(linkLine(link("no_roster"))).toMatchObject({
      text: "Add students to a class to link papers to them. Marking carries on.",
      actions: [{ kind: "go_to_classes", label: "Go to classes" }],
    })
  })
  it("offers Try again first when the cover could not be read just now", () => {
    expect(linkLine(link("read_failed"))).toMatchObject({
      text: "We couldn’t check the name just now.",
      actions: [{ kind: "retry_read", label: "Try again", primary: true }, { kind: "choose", label: "Choose student" }],
    })
  })
  it("says a declined paper is not linked, with a change action", () => {
    const line = linkLine(link("declined"))
    expect(line).toMatchObject({ text: "Not linked to a student", actions: [{ kind: "change", label: "change" }] })
    expect(linkLineText(line!)).toBe("Not linked to a student · change")
  })
  it("says the student left when a linked paper has no student any more", () => {
    expect(linkLine(link("confirmed", null))).toMatchObject({ text: "This student has left your class.", actions: [{ kind: "choose", label: "Choose student" }] })
  })
  it("has copy for a failed save, a taken student, and a student who left", () => {
    expect(linkLine(link("confirmed", AMIRA), { kind: "save_failed" })).toMatchObject({ text: "We couldn’t save that. Try again.", actions: [{ kind: "retry_save", label: "Try again" }] })
    expect(linkLine(link("weak"), { kind: "taken", name: "Amira Hassan" })).toMatchObject({
      text: "Another paper in this upload is already Amira Hassan’s.",
      actions: [{ kind: "choose", label: "Choose student" }],
    })
    expect(linkLine(link("weak"), { kind: "left_class" })).toMatchObject({ text: "This student has left your class." })
  })
  it("has no line for a paper that is not in a batch", () => {
    expect(linkLine(null)).toBeNull()
    expect(linkLine(undefined)).toBeNull()
  })
  it("tells the old student they can no longer see a moved paper", () => {
    expect(movedToast("Amira Hassan", "Omar Yusuf")).toBe("Moved to Amira Hassan. Omar Yusuf can no longer see it.")
  })
})

describe("releaseConfirmCopy", () => {
  it("titles the confirm with the count and promises students and parents see marks", () => {
    expect(releaseConfirmCopy(3, 0)).toEqual({
      title: "Release 3 papers to students?",
      body: "Each student and their parents will see their marks.",
      missing: null,
      confirm: "Release",
      cancel: "Not yet",
    })
    expect(releaseConfirmCopy(1, 0).title).toBe("Release 1 paper to students?")
  })
  it("adds how many papers still need a name", () => {
    expect(releaseConfirmCopy(3, 2).missing).toBe("2 papers still need a name. They’ll be released when you choose one.")
    expect(releaseConfirmCopy(3, 1).missing).toBe("1 paper still needs a name. It’ll be released when you choose one.")
  })
})

const NOW = new Date("2026-12-04T12:00:00Z")
const up = (over: Partial<RecentUpload>): RecentUpload => ({
  paperId: "p1", title: "Class 10B", code: "0580/42", uploadedAt: "2026-12-04T11:58:00Z", papers: 5,
  kind: "marked", done: 5, total: 5, toReview: 0, namesNeedYou: 0, batchId: "b1", released: false, notShown: false, classResults: [], link: null, ...over,
})

describe("recentRowFromUpload for batches", () => {
  it("offers Check names when names need the teacher", () => {
    const row = recentRowFromUpload(up({ namesNeedYou: 2 }), NOW)
    expect(row.action).toMatchObject({ kind: "names", label: "Check names" })
    expect(row.status.text).toBe("2 names need you")
  })
  it("offers Release when unreleased, every name is settled and papers are ready", () => {
    const row = recentRowFromUpload(up({ readyToRelease: 5 }), NOW)
    expect(row.action).toMatchObject({ kind: "release", label: "Release" })
    expect(row.sub).toContain("5 papers · 5 marked · not released to students yet")
  })
  it("offers no Release when nothing is ready, and opens the marking board instead", () => {
    const row = recentRowFromUpload(up({ readyToRelease: 0 }), NOW)
    expect(row.action).toMatchObject({ kind: "open", label: "Open" })
    expect(row.openTo).toBe("/teacher/upload/p1")
  })
  it("offers Open on a released batch and says it went to students", () => {
    const row = recentRowFromUpload(up({ released: true, classResults: [{ classId: "c1", className: "10B", examKey: "k", papers: 5 }] }), NOW)
    expect(row.action).toMatchObject({ kind: "open", label: "Open" })
    expect(row.sub).toContain("5 papers · released to students")
  })
  it("says none were linked when a released batch reached no class, and offers no Open (it would only reach the review queue)", () => {
    const row = recentRowFromUpload(up({ released: true, classResults: [] }), NOW)
    expect(row.sub).toContain("5 papers · none linked to a student")
    expect(row.action).toBeNull()
    expect(row.openTo).toBeUndefined()
  })
  it("keeps the review chip pointing at the review queue", () => {
    const row = recentRowFromUpload(up({ released: true, toReview: 3, classResults: [{ classId: "c1", className: "10B", examKey: "k", papers: 5 }] }), NOW)
    expect(row.chip).toEqual({ text: "3 to review", to: "/teacher/review" })
  })
  it("takes a single paper's Release from the server's count", () => {
    const single = up({ papers: 1, link: link("auto", AMIRA), readyToRelease: 1 })
    expect(recentRowFromUpload(single, NOW).action).toMatchObject({ kind: "release" })
    expect(recentRowFromUpload(single, NOW).link?.text).toBe("Marked as Amira Hassan")
    const unlinked = up({ papers: 1, link: link("declined"), readyToRelease: 0 })
    expect(recentRowFromUpload(unlinked, NOW).action).toMatchObject({ kind: "open" })
  })
  it("never works the ready count out from the row: a row with no count offers no Release", () => {
    // 30 papers, no name needs the teacher (declined or no roster): the old derivation said 30 were ready.
    const row = recentRowFromUpload(up({ papers: 30, done: 30, total: 30, namesNeedYou: 0 }), NOW)
    expect(row.action).toMatchObject({ kind: "open" })
    expect(recentRowFromUpload(up({ papers: 1, link: link("auto", AMIRA) }), NOW).action).toMatchObject({ kind: "open" })
  })
  it("reads the count the server sends on a recent row, the shape production uses", () => {
    const wire = JSON.parse(
      '{"paperId":"p0","title":"Class 10B","code":"0580/42","uploadedAt":"2026-12-04T11:58:00Z","papers":30,"kind":"marked","done":30,"total":30,"toReview":0,"namesNeedYou":0,"readyToRelease":0,"batchId":"b1","link":null,"released":false,"notShown":false,"classResults":[]}',
    ) as RecentUpload
    expect(recentRowFromUpload(wire, NOW).action).toMatchObject({ kind: "open" })
    expect(recentRowFromUpload({ ...wire, readyToRelease: 28 }, NOW).action).toMatchObject({ kind: "release" })
  })
  it("offers Try again on a released batch of several papers as one retry of the whole batch", () => {
    const row = recentRowFromUpload(up({ papers: 30, released: true, notShown: true }), NOW)
    expect(row.status.text).toBe("Not shown to the student yet")
    expect(row.action).toMatchObject({ kind: "show_batch", label: "Try again" })
    expect(row.batchId).toBe("b1")
  })
  it("puts the name line on a single paper's row and no Check names action", () => {
    const row = recentRowFromUpload(up({ papers: 1, namesNeedYou: 1, link: link("weak") }), NOW)
    expect(row.link?.text).toBe("Who is this paper for?")
    expect(row.action).toBeNull()
  })
  it("offers Try again on a released paper the student cannot see yet", () => {
    const row = recentRowFromUpload(up({ papers: 1, released: true, notShown: true, link: link("auto", AMIRA) }), NOW)
    expect(row.status.text).toBe("Not shown to the student yet")
    expect(row.action).toMatchObject({ kind: "show", label: "Try again" })
  })
  it("leaves a colleague's row, which carries no release state, as a plain upload", () => {
    const row = recentRowFromUpload(up({ released: undefined, link: undefined, uploaderName: "Ms Haddad" }), NOW)
    expect(row.sub).toMatch(/by Ms Haddad$/)
    // No results link, so Open would only reach the review queue: not offered.
    expect(row.action).toBeNull()
    const results = { kind: "class_exam" as const, classId: "c9", examKey: "k9", studentId: null, attemptId: null }
    const linked = recentRowFromUpload(up({ released: undefined, link: undefined, uploaderName: "Ms Haddad", results }), NOW)
    expect(linked.action).toMatchObject({ kind: "open" })
    expect(linked.openTo).toBe("/teacher/classes/c9/papers/k9")
  })
})

describe("openTarget", () => {
  const cls = (classId: string, papers = 2) => ({ classId, className: `Class ${classId}`, examKey: "0580-42", papers })
  it("opens the upload's marking board before release", () => {
    expect(openTarget(up({ released: false }))).toBe("/teacher/upload/p1")
  })
  it("opens the student's paper for a released batch of one", () => {
    const results = { kind: "student_paper" as const, classId: null, examKey: null, studentId: "s1", attemptId: "a1" }
    expect(openTarget(up({ papers: 1, released: true, results }))).toBe("/teacher/students/s1/papers/a1")
  })
  it("opens the class page when one class holds the results", () => {
    expect(openTarget(up({ released: true, classResults: [cls("c1")] }))).toBe("/teacher/classes/c1/papers/0580-42")
  })
  it("asks which class when several hold results", () => {
    expect(openTarget(up({ released: true, classResults: [cls("c1"), cls("c2")] }))).toBe("pick-class")
  })
  it("falls back to the review queue when a released batch reached no class", () => {
    expect(openTarget(up({ released: true, classResults: [] }))).toBe("/teacher/review")
  })
  it("keeps the old results link for a paper uploaded before batches", () => {
    const results = { kind: "class_exam" as const, classId: "c9", examKey: "k9", studentId: null, attemptId: null }
    expect(openTarget(up({ batchId: null, released: undefined, results }))).toBe("/teacher/classes/c9/papers/k9")
  })
})

describe("runBulkUpload", () => {
  const files = Array.from({ length: 7 }, (_, i) => ({ key: `k${i}`, file: new File(["%PDF"], `p${i}.pdf`) }))

  function fakeApi() {
    const createBatch = vi.fn(async () => ({ batchId: "batch-1" }))
    let inFlight = 0
    let peak = 0
    const upload = vi.fn(async (_file: File, opts: { batchId: string; onProgress?: (p: { loaded: number; total: number }) => void }) => {
      inFlight++
      peak = Math.max(peak, inFlight)
      opts.onProgress?.({ loaded: 5, total: 10 })
      await new Promise((r) => setTimeout(r, 5))
      inFlight--
      return { paperId: `paper-${Math.random()}` }
    })
    return { createBatch, upload, peak: () => peak }
  }

  it("opens one batch, uploads every file into it, and keeps at most three in flight", async () => {
    const api = fakeApi()
    const result = await runBulkUpload({ files, api })
    expect(api.createBatch).toHaveBeenCalledTimes(1)
    expect(api.upload).toHaveBeenCalledTimes(7)
    for (const call of api.upload.mock.calls) expect(call[1].batchId).toBe("batch-1")
    expect(api.peak()).toBeLessThanOrEqual(3)
    expect(api.peak()).toBeGreaterThan(1)
    expect(result.batchId).toBe("batch-1")
    expect(result.failed).toEqual([])
  })
  it("sends a single file through the same path, as a batch of one", async () => {
    const api = fakeApi()
    await runBulkUpload({ files: files.slice(0, 1), api })
    expect(api.createBatch).toHaveBeenCalledTimes(1)
    expect(api.upload.mock.calls[0][1].batchId).toBe("batch-1")
  })
  it("reports start, progress and done for each tile as it goes", async () => {
    const api = fakeApi()
    const events: string[] = []
    await runBulkUpload({
      files: files.slice(0, 2),
      api,
      onStart: (key) => events.push(`start:${key}`),
      onProgress: (key, p) => events.push(`progress:${key}:${p.loaded}/${p.total}`),
      onDone: (key) => events.push(`done:${key}`),
    })
    expect(events).toContain("start:k0")
    expect(events).toContain("progress:k1:5/10")
    expect(events).toContain("done:k0")
  })
  it("marks only the failing file as failed and carries on with the rest", async () => {
    const api = fakeApi()
    api.upload.mockImplementationOnce(async () => {
      throw new Error("boom")
    })
    const failedKeys: string[] = []
    const result = await runBulkUpload({ files: files.slice(0, 4), api, onFail: (key) => failedKeys.push(key) })
    expect(api.upload).toHaveBeenCalledTimes(4)
    expect(result.failed).toHaveLength(1)
    expect(failedKeys).toEqual(result.failed.map((f) => f.key))
  })
  it("fails every file when the batch cannot be opened, and uploads nothing", async () => {
    const api = fakeApi()
    api.createBatch.mockRejectedValueOnce(new Error("offline"))
    const failedKeys: string[] = []
    const result = await runBulkUpload({ files: files.slice(0, 3), api, onFail: (key) => failedKeys.push(key) })
    expect(api.upload).not.toHaveBeenCalled()
    expect(failedKeys).toEqual(["k0", "k1", "k2"])
    expect(result.batchId).toBeNull()
  })
  it("uploads into an existing batch without opening another, so a retry joins its batch", async () => {
    const api = fakeApi()
    const result = await runBulkUpload({ files: files.slice(0, 1), api, batchId: "batch-9" })
    expect(api.createBatch).not.toHaveBeenCalled()
    expect(api.upload.mock.calls[0][1].batchId).toBe("batch-9")
    expect(result.batchId).toBe("batch-9")
  })
})

describe("retrying failed uploads", () => {
  const failed = (key: string, over: Partial<FailedUpload> = {}): FailedUpload => ({ key, group: "g1", batchId: "b1", closed: false, ...over })

  it("knows a released or missing batch from any other failure", () => {
    expect(isBatchClosed(Object.assign(new Error("released"), { status: 409 }))).toBe(true)
    expect(isBatchClosed(Object.assign(new Error("gone"), { status: 404 }))).toBe(true)
    expect(isBatchClosed(Object.assign(new Error("offline"), { status: 0 }))).toBe(false)
    expect(isBatchClosed(Object.assign(new Error("server"), { status: 503 }))).toBe(false)
    expect(isBatchClosed(new Error("no status"))).toBe(false)
  })
  it("retries a file into the batch it was part of, with the others that failed alongside it", () => {
    const plan = retryPlan([failed("a"), failed("b"), failed("c", { group: "g2", batchId: "b2" })], "a")
    expect(plan).toEqual({ keys: ["a", "b"], batchId: "b1" })
  })
  it("sends files into a new batch when theirs was released, since a released batch takes nothing more", () => {
    const plan = retryPlan([failed("a", { closed: true }), failed("b", { closed: true })], "b")
    expect(plan).toEqual({ keys: ["a", "b"], batchId: null })
  })
  it("keeps files that failed for another reason out of a new batch, and out of the closed ones' way", () => {
    const rows = [failed("a", { closed: true }), failed("b")]
    expect(retryPlan(rows, "a")).toEqual({ keys: ["a"], batchId: null })
    expect(retryPlan(rows, "b")).toEqual({ keys: ["b"], batchId: "b1" })
  })
  it("retries every file of a batch that could not be opened into one new batch", () => {
    const rows = ["a", "b", "c"].map((key) => failed(key, { batchId: null }))
    expect(retryPlan(rows, "b")).toEqual({ keys: ["a", "b", "c"], batchId: null })
  })
  it("has no plan for a file that is not failed", () => {
    expect(retryPlan([failed("a")], "z")).toBeNull()
  })
  it("opens one batch for thirty files whose first batch could not be opened, however the retry is pressed", async () => {
    const files = Array.from({ length: 30 }, (_, i) => ({ key: `k${i}`, file: new File(["%PDF"], `p${i}.pdf`) }))
    const createBatch = vi.fn<() => Promise<{ batchId: string }>>()
    createBatch.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ batchId: "b-new" })
    const upload = vi.fn(async () => ({ paperId: "p" }))
    const rows: FailedUpload[] = []
    await runBulkUpload({ files, api: { createBatch, upload }, onFail: (key, error) => rows.push({ key, group: "g1", batchId: null, closed: isBatchClosed(error) }) })
    expect(rows).toHaveLength(30)
    const plan = retryPlan(rows, "k17")
    expect(plan?.keys).toHaveLength(30)
    await runBulkUpload({ files: files.filter((f) => plan?.keys.includes(f.key)), api: { createBatch, upload }, batchId: plan?.batchId ?? undefined })
    expect(createBatch).toHaveBeenCalledTimes(2) // the failed open, then one open for all thirty
    expect(upload).toHaveBeenCalledTimes(30)
  })
  it("lists the batches this tab is still sending files to, queued files included", () => {
    const sending = batchesBeingSent([
      { state: "sending", batchId: "b1" },
      { state: "sent", batchId: "b2" },
      { state: "failed", batchId: "b3" },
      { state: "sending" }, // its batch is not open yet
    ])
    expect([...sending]).toEqual(["b1"])
  })
})

describe("holding Release while files are still going up", () => {
  const row = (over: Partial<RecentRow> = {}): RecentRow => ({
    key: "p1", title: "Class 10B", sub: "3 papers", status: { text: "Marked", tone: "ok" },
    action: { kind: "release", label: "Release", tone: "primary" }, paperId: "p1", batchId: "b1", paperCount: 3, ...over,
  })
  it("swaps Release for a calm status on a batch still being sent to", () => {
    const held = holdRelease(row(), new Set(["b1"]))
    expect(held.action).toBeNull()
    expect(held.status).toEqual({ text: "Still sending files", tone: "muted" })
  })
  it("leaves every other row alone", () => {
    const sending = new Set(["b1"])
    const other = row({ batchId: "b2" })
    expect(holdRelease(other, sending)).toBe(other)
    const open = row({ action: { kind: "open", label: "Open", tone: "outline" } })
    expect(holdRelease(open, sending)).toBe(open)
    const plain = row()
    expect(holdRelease(plain, new Set())).toBe(plain)
  })
})

const OPTION: StudentOption = { studentId: "s-amira", displayName: "Amira Hassan", className: "10B", suggested: true }
const RESULT: StudentOptions = { link: link("confirmed", AMIRA), options: [OPTION] }

describe("optimistic student choice", () => {
  it("shows a chosen student as confirmed at once, and no student as declined", () => {
    expect(optimisticLink(OPTION)).toEqual(link("confirmed", AMIRA))
    expect(optimisticLink(null)).toEqual(link("declined"))
  })
  it("applies the choice before the server answers and keeps it on success", async () => {
    const order: string[] = []
    const result = await chooseStudent({
      option: OPTION,
      snapshot: () => "before",
      apply: () => order.push("apply"),
      restore: () => order.push("restore"),
      put: async (id) => {
        order.push(`put:${id}`)
        return RESULT
      },
    })
    expect(order).toEqual(["apply", "put:s-amira"])
    expect(result).toEqual({ ok: true, options: RESULT })
  })
  it("sends studentId null for Not in this list", async () => {
    const put = vi.fn(async () => RESULT)
    await chooseStudent({ option: null, snapshot: () => 0, apply: () => undefined, restore: () => undefined, put })
    expect(put).toHaveBeenCalledWith(null)
  })
  it("rolls back on 403 with the student-left copy", async () => {
    const restore = vi.fn()
    const result = await chooseStudent({
      option: OPTION, snapshot: () => "snap", apply: () => undefined, restore,
      put: async () => { throw Object.assign(new Error("no"), { status: 403 }) },
    })
    expect(restore).toHaveBeenCalledWith("snap")
    expect(result).toEqual({ ok: false, problem: { kind: "left_class" } })
  })
  it("rolls back on 409 with the taken copy naming the chosen student", async () => {
    const restore = vi.fn()
    const result = await chooseStudent({
      option: OPTION, snapshot: () => "snap", apply: () => undefined, restore,
      put: async () => { throw Object.assign(new Error("no"), { status: 409 }) },
    })
    expect(restore).toHaveBeenCalledWith("snap")
    expect(result).toEqual({ ok: false, problem: { kind: "taken", name: "Amira Hassan" } })
  })
  it("rolls back on any other failure with the save-failed copy", () => {
    expect(choiceProblem(Object.assign(new Error("x"), { status: 503 }), "Amira Hassan")).toEqual({ kind: "save_failed" })
    expect(choiceProblem(new Error("network"), null)).toEqual({ kind: "save_failed" })
  })
})

describe("patching cached rows", () => {
  const list: RecentUploadList = {
    uploads: [
      up({ paperId: "p1", papers: 1, namesNeedYou: 1, link: link("weak") }),
      up({ paperId: "p2", batchId: "b2", papers: 4 }),
    ],
  }
  it("replaces a single paper's link and recounts its names", () => {
    const next = patchRecentLink(list, "p1", link("confirmed", AMIRA))
    expect(next.uploads[0].link).toEqual(link("confirmed", AMIRA))
    expect(next.uploads[0].namesNeedYou).toBe(0)
    expect(next.uploads[1]).toBe(list.uploads[1])
  })
  it("recounts a single marked paper's ready count with its link, so Release follows the choice", () => {
    expect(patchRecentLink(list, "p1", link("confirmed", AMIRA)).uploads[0].readyToRelease).toBe(1)
    expect(patchRecentLink(list, "p1", link("declined")).uploads[0].readyToRelease).toBe(0)
    const marking: RecentUploadList = { uploads: [up({ paperId: "p3", papers: 1, kind: "marking", link: link("reading") })] }
    expect(patchRecentLink(marking, "p3", link("confirmed", AMIRA)).uploads[0].readyToRelease).toBe(0)
  })
  const batch: Batch = {
    batchId: "b1", released: false, releasedAt: null, namesNeedYou: 1, readyToRelease: 1, classResults: [],
    papers: [
      { paperId: "a", status: "complete", link: link("auto", AMIRA), released: false, notShown: false },
      { paperId: "b", status: "complete", link: link("weak"), released: false, notShown: false },
    ],
  }
  it("recounts names and ready papers when a batch paper is relinked", () => {
    const next = patchBatchLink(batch, "b", link("confirmed", { studentId: "s2", displayName: "Omar Yusuf" }))
    expect(next.namesNeedYou).toBe(0)
    expect(next.readyToRelease).toBe(2)
    expect(batch.namesNeedYou).toBe(1)
  })
  it("does not count a paper still marking as ready", () => {
    const marking: Batch = { ...batch, papers: [{ ...batch.papers[0], status: "processing" }, batch.papers[1]] }
    expect(patchBatchLink(marking, "b", link("declined")).readyToRelease).toBe(0)
  })
})
