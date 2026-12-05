import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { DraftListing, ReferenceRow, ReferenceSummary } from "@/lib/adminReference"
import { stubHost } from "./support/adminHost"

vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

let model: typeof import("@/portals/admin/screens/reference/draftModel")
let adminEnv: typeof import("@/lib/adminEnv")
// From the same module instance the model uses: stubHost resets the registry.
let ApiError: typeof import("@/lib/api").ApiError
let ZipMember: typeof import("@/lib/zipEntries").ZipMember

beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  adminEnv = await import("@/lib/adminEnv")
  ;({ ApiError } = await import("@/lib/api"))
  ;({ ZipMember } = await import("@/lib/zipEntries"))
  model = await import("@/portals/admin/screens/reference/draftModel")
})
afterEach(() => {
  vi.unstubAllGlobals()
})

const HASH = "a".repeat(64)
const MOVED = "b".repeat(64)
const KEY = { kind: "component", board: "caie", subjectCode: "9001", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 1, paperVariant: 1 }
const LIVE = { ...KEY, maxMark: 56, thresholds: { "A*": 44, A: 37 }, verified: false, sourceUrl: "https://example.org/sample.pdf" }

function row(over: Partial<ReferenceRow> = {}): ReferenceRow {
  return { keyId: "k1", key: KEY, row: LIVE, rowSha256: HASH, owner: "admin:x", lockedReason: null, draft: null, updatedAt: null, ...over }
}

function summary(over: Partial<ReferenceSummary>): ReferenceSummary {
  return { environment: "staging", writable: true, schemaRevision: "1", referenceVersion: 1, datasets: [], ...over }
}

function apiError(status: number, detail: unknown = null): InstanceType<typeof ApiError> {
  return new ApiError(status, "SECRET server text", detail)
}

describe("who may write", () => {
  it("only staging, named staging by the server, and writable", () => {
    expect(model.canWrite("staging", summary({}))).toBe(true)
    expect(model.canWrite("production", summary({}))).toBe(false)
    expect(model.canWrite("production", summary({ environment: "production" }))).toBe(false)
    expect(model.canWrite("staging", summary({ writable: false }))).toBe(false)
    expect(model.canWrite("staging", summary({ environment: "production" }))).toBe(false)
    expect(model.canWrite("staging", undefined)).toBe(false)
    expect(model.canWrite(null, summary({}))).toBe(false)
  })

  it("never edits a locked row, the question papers or a row that is gone", () => {
    expect(model.canEdit("grade_boundaries", row())).toBe(true)
    expect(model.canEdit("grade_boundaries", row({ lockedReason: "teacher" }))).toBe(false)
    expect(model.canEdit("question_papers", row())).toBe(false)
    // Deleted between the server's two reads: nothing to edit from.
    expect(model.canEdit("grade_boundaries", row({ row: null, rowSha256: null }))).toBe(false)
    expect(model.rowGone(row({ row: null, rowSha256: null }))).toBe(true)
    // A draft of a row not live yet is not gone; it is waiting for review.
    expect(model.rowGone(row({ row: null, rowSha256: null, draft: { id: "d", op: "upsert", revision: 1, payload: LIVE, baseSha256: null, stale: false } }))).toBe(false)
    expect(model.canEdit("grade_boundaries", row({ row: null, rowSha256: null, draft: { id: "d", op: "upsert", revision: 1, payload: LIVE, baseSha256: null, stale: false } }))).toBe(false)
  })
})

describe("the editor", () => {
  it("offers the row's own fields and never its key", () => {
    const fields = model.editorFields("grade_boundaries", row())
    const names = fields.map((field) => field.name)
    expect(names).toEqual(expect.arrayContaining(["maxMark", "thresholds.A*", "thresholds.A", "verified", "sourceUrl"]))
    for (const key of Object.keys(KEY)) expect(names).not.toContain(key)
    expect(fields.find((field) => field.name === "verified")?.kind).toBe("boolean")
    expect(fields.find((field) => field.name === "thresholds.A")?.kind).toBe("number")
  })

  it("keeps a mark scheme's scheme and a file's measured facts out of reach", () => {
    const scheme = model.editorFields("mark_schemes", row({ key: { subjectCode: "9001" }, row: { subjectCode: "9001", maximumMark: 80, scheme: { questions: [] }, sourceDocument: null } }))
    expect(scheme.map((field) => field.name)).toEqual(["maximumMark"])
    const file = model.editorFields("corpus_files", row({ key: { sha256: HASH }, row: { sha256: HASH, kind: "other", filename: "a.pdf", contentType: "application/pdf", bytes: 4, pages: 1, sourceUrl: null, paper: null } }))
    expect(file.map((field) => field.name).sort()).toEqual(["kind", "sourceUrl"])
    expect(file.find((field) => field.name === "kind")?.kind).toBe("choice")
  })

  it("starts from a pending draft's values when the row has one", () => {
    const session = model.openSession("grade_boundaries", row({ draft: { id: "d1", op: "upsert", revision: 3, payload: { ...LIVE, maxMark: 60 }, baseSha256: HASH, stale: false } }), "staging")
    expect(session.values.maxMark).toBe("60")
    expect(model.saveBody(session, "upsert")).toMatchObject({ draftRevision: 3, baseSha256: HASH })
    expect(session.staleDraft).toBeNull()
  })

  it("sends a draft's own base with its revision, not the live row's", () => {
    const session = model.openSession("grade_boundaries", row({ draft: { id: "d1", op: "upsert", revision: 3, payload: { ...LIVE, maxMark: 60 }, baseSha256: MOVED, stale: true } }), "staging")
    expect(session.base).toBe(MOVED)
    expect(model.saveBody(session, "upsert")).toMatchObject({ draftRevision: 3, baseSha256: MOVED })
  })

  it("says when the draft is out of date, so it is discarded instead of saved again", () => {
    const stale = model.openSession("grade_boundaries", row({ draft: { id: "d1", op: "upsert", revision: 3, payload: LIVE, baseSha256: MOVED, stale: true } }), "staging")
    expect(stale.staleDraft).toEqual({ id: "d1", revision: 3 })
    const removal = model.openSession("grade_boundaries", row({ draft: { id: "d2", op: "delete", revision: 1, payload: null, baseSha256: MOVED, stale: true } }), "staging")
    expect(removal.values.maxMark).toBe("56")
    expect(removal.staleDraft).toEqual({ id: "d2", revision: 1 })
  })

  it("only opens in staging", () => {
    expect(() => model.openSession("grade_boundaries", row(), "production")).toThrow(model.EnvironmentMovedError)
  })

  it("refuses to open from a row that is gone", () => {
    expect(() => model.openSession("grade_boundaries", row({ row: null, rowSha256: null }), "staging")).toThrow(model.RowGoneError)
  })

  it("builds the whole row back, changing only what was typed", () => {
    let session = model.openSession("grade_boundaries", row(), "staging")
    session = model.typed(session, "thresholds.A", "38")
    session = model.typed(session, "sourceUrl", "")
    const body = model.saveBody(session, "upsert")
    expect(body).toEqual({
      op: "upsert",
      key: KEY,
      payload: { ...LIVE, thresholds: { "A*": 44, A: 38 }, sourceUrl: null },
      baseSha256: HASH,
      origin: "admin",
    })
    expect(model.isDirty(session)).toBe(true)
    expect(model.isDirty(model.typed(model.typed(session, "thresholds.A", "37"), "sourceUrl", "https://example.org/sample.pdf"))).toBe(false)
  })

  it("leaves every field the admin did not touch exactly as it was", () => {
    const start = { ...LIVE, verified: null, sourceUrl: " https://example.org/sample.pdf ", maxMark: "56" }
    const session = model.typed(model.openSession("grade_boundaries", row({ row: start }), "staging"), "thresholds.A", "38")
    expect(model.saveBody(session, "upsert").payload).toEqual({ ...start, thresholds: { "A*": 44, A: 38 } })
  })

  it("asks to remove with the row's key and base, and no payload", () => {
    const body = model.saveBody(model.openSession("grade_boundaries", row(), "staging"), "delete")
    expect(body).toEqual({ op: "delete", key: KEY, baseSha256: HASH, origin: "admin" })
  })

  it("names what is wrong before anything is sent", () => {
    let session = model.openSession("grade_boundaries", row(), "staging")
    session = model.typed(model.typed(session, "maxMark", "fifty"), "sourceUrl", "javascript:alert(1)")
    expect(Object.keys(model.fieldErrors(session))).toEqual(["maxMark", "sourceUrl"])
  })

  it("keeps the typed values and the base when the list refetches", () => {
    let session = model.openSession("grade_boundaries", row(), "staging")
    session = model.typed(session, "maxMark", "70")
    const after = model.refreshed(session, row({ rowSha256: MOVED, row: { ...LIVE, maxMark: 99 } }))
    expect(after.values.maxMark).toBe("70")
    expect(after.base).toBe(HASH)
    expect(model.saveBody(after, "upsert").baseSha256).toBe(HASH)
    expect(after.liveMoved).toBe(true)
    expect(model.refreshed(session, row()).liveMoved).toBe(false)
    expect(model.refreshed(session, undefined)).toBe(session)
  })

  it("is sent to the environment it was opened in, and nowhere once that changes", () => {
    const session = model.openSession("grade_boundaries", row(), "staging")
    expect(model.saveRequest(session, "upsert")?.options.env).toBe("staging")
    adminEnv.setAdminEnv("production")
    expect(model.saveRequest(session, "upsert")).toBeNull()
  })
})

describe("when the row moved", () => {
  const current = { key: KEY, keyId: "k1", row: { ...LIVE, maxMark: 60 }, owner: "corpus:x", rowSha256: MOVED }

  it("reads row_changed with the row as it is now", () => {
    expect(model.conflictFrom(apiError(409, { code: "row_changed", current }))).toEqual({ code: "row_changed", current })
    expect(model.conflictFrom(apiError(409, { code: "row_changed", current: null }))).toEqual({ code: "row_changed", current: null })
  })

  it("puts the typed values beside the current ones", () => {
    const session = model.typed(model.openSession("grade_boundaries", row(), "staging"), "maxMark", "70")
    const lines = model.conflictLines(session, current)
    expect(lines).toContainEqual({ name: "maxMark", label: "Max mark", yours: "70", current: "60" })
  })

  it("starts again from the current row without losing what was typed", () => {
    const session = model.typed(model.openSession("grade_boundaries", row(), "staging"), "maxMark", "70")
    const again = model.restart(session, current)
    expect(again.base).toBe(MOVED)
    expect(again.values.maxMark).toBe("60")
    expect(again.earlier?.maxMark).toBe("70")
    expect(again.conflict).toBeNull()
  })

  it("reads the other refusals", () => {
    const draft = { id: "d", revision: 2 }
    expect(model.conflictFrom(apiError(409, { code: "draft_changed", draft }))).toMatchObject({ code: "draft_changed" })
    expect(model.conflictFrom(apiError(409, { code: "draft_exists", draft }))).toMatchObject({ code: "draft_exists" })
    expect(model.conflictFrom(apiError(409, { code: "protected_row", reason: "teacher" }))).toEqual({ code: "protected_row", reason: "teacher" })
    expect(model.conflictFrom(apiError(422, { code: "invalid", issues: [{ row: 0, field: "maxMark", message: "Too big.", level: "error" }] }))).toEqual({
      code: "invalid",
      issues: [{ field: "maxMark", message: "Too big." }],
    })
    const other = model.conflictFrom(apiError(500, { code: "internal" }))
    expect(other.code).toBe("other")
    expect(JSON.stringify(other)).not.toContain("SECRET")
  })
})

function listing(over: Partial<DraftListing>): DraftListing {
  return {
    id: "d1",
    dataset: "grade_boundaries",
    key: KEY,
    keyId: "k1",
    op: "upsert",
    payload: LIVE,
    baseSha256: HASH,
    revision: 1,
    origin: "admin",
    status: "pending",
    importId: null,
    uploadId: null,
    changesetId: null,
    createdBy: null,
    createdAt: "2026-11-30T10:00:00Z",
    live: { row: LIVE, owner: null },
    stale: false,
    ...over,
  }
}

describe("publishing", () => {
  it("never selects a stale draft", () => {
    const drafts = [listing({ id: "a" }), listing({ id: "b", stale: true, revision: 4 })]
    expect(model.selectable(drafts[1])).toBe(false)
    expect(model.publishRefs(drafts, new Set(["a", "b"]))).toEqual([{ id: "a", revision: 1 }])
    expect(model.initialSelection(drafts)).toEqual(new Set(["a"]))
  })

  it("keeps the request id after no answer and replaces it after one", () => {
    const first = model.newRequestId()
    expect(first).toMatch(/^[0-9a-f-]{36}$/)
    for (const lost of [apiError(0), apiError(502), apiError(503), apiError(504), apiError(408), apiError(429), apiError(409, { code: "busy_retry" })]) {
      expect(model.outcomeOf(lost)).toBe("uncertain")
      expect(model.nextRequestId(first, lost)).toBe(first)
    }
    for (const answer of [apiError(409, { code: "stale_drafts", rows: [] }), apiError(422, { code: "invalid", issues: [] }), apiError(409, { code: "draft_changed" })]) {
      expect(model.outcomeOf(answer)).toBe("refused")
      expect(model.nextRequestId(first, answer)).not.toBe(first)
    }
  })

  it("names the stale drafts and the issues a refusal lists", () => {
    const problem = model.publishProblem(
      apiError(409, { code: "stale_drafts", rows: [{ draftId: "b", dataset: "grade_boundaries", key: KEY, keyId: "k1", baseSha256: HASH, currentSha256: MOVED }], protected: [], issues: [] }),
    )
    expect(problem.staleIds).toEqual(["b"])
    expect(problem.retry).toBe(false)
    const invalid = model.publishProblem(apiError(422, { code: "invalid", issues: [{ draftId: "a", dataset: "exam_dates", field: "examDate", message: "Use a date.", level: "error" }] }))
    expect(invalid.issues).toEqual(["examDate: Use a date."])
    expect(model.publishProblem(apiError(0)).retry).toBe(true)
    expect(JSON.stringify(model.publishProblem(apiError(500, { code: "internal" })))).not.toContain("SECRET")
  })

  it("never offers to roll back again after a validation refusal", () => {
    const problem = model.rollbackProblem(apiError(422, { code: "invalid", issues: [{ row: null, field: "maximumMark", message: "The paper total changed.", level: "error" }] }))
    expect(problem.retry).toBe(false)
    expect(problem.issues).toEqual(["maximumMark: The paper total changed."])
    expect(model.rollbackProblem(apiError(409, { code: "rows_changed", rows: [{ dataset: "exam_dates", key: { subjectCode: "9001" }, keyId: "x", reason: "changed" }] })).rows).toHaveLength(1)
    expect(model.rollbackProblem(apiError(0)).retry).toBe(true)
  })
})

describe("the upload plan", () => {
  it("adds a second choice of files to the waiting plan instead of replacing it", async () => {
    const first = await model.planFiles([file("9001_s24_qp_12.pdf"), file("notes.pdf")])
    const settled = first.map((item) => (item.file.name === "notes.pdf" ? model.withoutPaper(item) : item))
    const more = await model.planFiles([file("9002_w24_qp_31.pdf"), file("notes.pdf")])
    const plan = model.addToPlan(settled, more)
    expect(plan.map((item) => item.file.name)).toEqual(["9001_s24_qp_12.pdf", "notes.pdf", "9002_w24_qp_31.pdf"])
    // What the admin already settled stays settled.
    expect(plan[1]).toBe(settled[1])
    expect(model.addToPlan(plan, [])).toEqual(plan)
  })

  it("forgets the paper while the typed code is not a paper, so nothing waits on an old one", async () => {
    const [notes] = await model.planFiles([file("notes.pdf")])
    const set = model.typedPaper(notes, "9001/12 s24")
    expect(set.paper).toMatchObject({ subjectCode: "9001", paperNumber: 1, paperVariant: 2 })
    expect(model.readyToUpload([set])).toBe(true)
    const wrong = model.typedPaper(set, "9001/12 s24x")
    expect(wrong).toMatchObject({ paper: null, noPaper: false })
    expect(model.readyToUpload([wrong])).toBe(false)
    expect(model.typedPaper(wrong, "")).toMatchObject({ paper: null, noPaper: false })
    expect(model.readyToUpload([model.typedPaper(wrong, "9002/31 w24")])).toBe(true)
  })

  it("keeps files from different folders of one ZIP apart, and shows each one's path", async () => {
    const read = async function* () {
      yield new ZipMember([new Uint8Array(10)], "notes.pdf", "original/notes.pdf")
      yield new ZipMember([new Uint8Array(10)], "notes.pdf", "corrected/notes.pdf")
    }
    const items = model.addToPlan([], await model.planFiles([file("batch.zip")], read))
    expect(items.map((item) => item.label)).toEqual(["original/notes.pdf", "corrected/notes.pdf"])
    // The file itself keeps its own name: that is what is uploaded.
    expect(items.map((item) => item.file.name)).toEqual(["notes.pdf", "notes.pdf"])
    expect((await model.planFiles([file("notes.pdf")]))[0].label).toBe("notes.pdf")
  })

  it("closes after uploading only when every chosen file went up", async () => {
    const items = await model.planFiles([file("9001_s24_qp_12.pdf"), file("inner.zip.pdf")])
    const kept = [items[0], { ...items[1], refusal: "archive" as const }]
    expect(model.closesAfterUpload(items, 2, 2)).toBe(true)
    expect(model.closesAfterUpload(items, 1, 2)).toBe(false)
    expect(model.closesAfterUpload(items, 0, 0)).toBe(false)
    // A file kept back keeps the panel open, so its reason stays readable.
    expect(model.closesAfterUpload(kept, 1, 1)).toBe(false)
  })

  it("adds a file once even when it comes twice in one choice", async () => {
    const twice = await model.planFiles([file("9001_s24_qp_12.pdf"), file("9001_s24_qp_12.pdf")])
    expect(model.addToPlan([], twice)).toHaveLength(1)
  })

  const file = (name: string, size = 10) => new File([new Uint8Array(size)], name)

  it("matches papers from Cambridge names and asks about the rest", async () => {
    const items = await model.planFiles([file("9001_s24_qp_12.pdf"), file("notes.pdf")])
    expect(items[0]).toMatchObject({ kind: "question_paper", paper: { subjectCode: "9001", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 1, paperVariant: 2 } })
    expect(model.needsChoice(items[0])).toBe(false)
    expect(items[1]).toMatchObject({ kind: "other", paper: null, noPaper: false })
    expect(model.needsChoice(items[1])).toBe(true)
    expect(model.readyToUpload(items)).toBe(false)
    expect(model.readyToUpload([items[0], model.withoutPaper(items[1])])).toBe(true)
    expect(model.readyToUpload([])).toBe(false)
  })

  it("opens every ZIP into its files, a source-file ZIP too, and never plans the ZIP itself", async () => {
    const read = vi.fn(async function* (zip: File) {
      yield file(`${zip.name}/9001_w23_ms_21.pdf`)
      yield file("readme.pdf")
    })
    const items = await model.planFiles([file("batch.zip"), file("9001_s24_sf_12.ZIP")], read)
    expect(read).toHaveBeenCalledTimes(2)
    expect(items.map((item) => item.file.name)).toEqual(["batch.zip/9001_w23_ms_21.pdf", "readme.pdf", "9001_s24_sf_12.ZIP/9001_w23_ms_21.pdf", "readme.pdf"])
    expect(items.map((item) => item.from)).toEqual(["batch.zip", "batch.zip", "9001_s24_sf_12.ZIP", "9001_s24_sf_12.ZIP"])
    expect(items.every((item) => item.refusal === null)).toBe(true)
  })

  it("keeps back an archive inside the ZIP and a file of a type the server takes no copy of", async () => {
    const zipBytes = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0, 0])
    const read = async function* () {
      yield file("inner.zip")
      yield new File([zipBytes], "disguised.pdf")
      yield file("notes.docx")
      yield file("9001_s24_qp_12.pdf")
    }
    const items = await model.planFiles([file("batch.zip"), file("loose.exe")], read)
    expect(items.map((item) => [item.file.name, item.refusal])).toEqual([
      ["inner.zip", "archive"],
      ["disguised.pdf", "archive"],
      ["notes.docx", "unsupported_type"],
      ["9001_s24_qp_12.pdf", null],
      ["loose.exe", "unsupported_type"],
    ])
    // Kept back, so nothing to choose and nothing that holds up the rest.
    expect(items.filter((item) => item.refusal !== null).some(model.needsChoice)).toBe(false)
    expect(model.readyToUpload(items)).toBe(true)
  })

  it("says why a file was kept back, in plain words", async () => {
    const read = async function* () {
      yield file("inner.zip")
      yield file("notes.docx")
    }
    const [archive, other] = await model.planFiles([file("batch.zip")], read)
    const [empty] = await model.planFiles([file("hollow.zip")], async function* () {})
    const words = [archive, other, empty].map((item) => model.notUploadedMessage(item))
    expect(words[0]).toMatch(/archive inside the ZIP/)
    expect(words[1]).toMatch(/PDF, PNG, JPEG, MP3 or CSV/)
    expect(words[2]).toMatch(/no files in it/)
    for (const message of words) expect(message).not.toMatch(/_|SECRET/)
    expect(empty).toMatchObject({ refusal: "empty_zip", from: null })
  })

  it("sends only the files it can, and never one kept back", async () => {
    const upload = vi.fn(async () => ({ id: "draft" }))
    const read = async function* () {
      yield file("inner.zip")
      yield file("9001_s24_qp_12.pdf")
    }
    const items = await model.planFiles([file("batch.zip")], read)
    const results = await model.uploadPlan(items, upload)
    expect(upload).toHaveBeenCalledOnce()
    expect(upload.mock.calls[0]).toEqual([items[1]])
    expect(results).toHaveLength(1)
    expect(model.readyToUpload([items[0]])).toBe(false)
    expect(model.sendable(items)).toEqual([items[1]])
  })

  it("uploads nothing until every file is settled", async () => {
    const upload = vi.fn(async () => ({ id: "draft" }))
    const items = await model.planFiles([file("9001_s24_qp_12.pdf"), file("notes.pdf")])
    await expect(model.uploadPlan(items, upload)).rejects.toThrow(model.UnsettledPlanError)
    expect(upload).not.toHaveBeenCalled()
    const settled = [items[0], model.withPaper(items[1], model.parsePaperCode("9002/31 w24")!)]
    await model.uploadPlan(settled, upload)
    expect(upload).toHaveBeenCalledTimes(2)
    expect(upload.mock.calls[1]).toEqual([settled[1]])
  })

  it("reads a typed paper code", () => {
    expect(model.parsePaperCode("9002/31 w24")).toEqual({ board: "caie", subjectCode: "9002", sessionMonth: "oct_nov", sessionYear: 2024, paperNumber: 3, paperVariant: 1 })
    expect(model.parsePaperCode(" 9002/3 m25 ")).toMatchObject({ sessionMonth: "feb_mar", paperNumber: 3, paperVariant: 0 })
    for (const bad of ["", "9002", "9002/31", "9002/31 x24", "90/31 s24", "9002/031 s24"]) expect(model.parsePaperCode(bad)).toBeNull()
  })
})

describe("why a file did not upload", () => {
  it("shows the server's own issues under the generic line when no specific copy fits", () => {
    const long = "x".repeat(400)
    const err = apiError(422, { code: "invalid", reason: "draft_refused", issues: [{ row: null, field: "paper", message: "There is no such paper.", level: "error" }, { message: long }, { field: "kind" }, "junk", ...Array.from({ length: 8 }, (_, i) => ({ message: `Issue ${i}` }))] })
    expect(model.uploadFailureMessage(err)).toBe("This file didn't pass its checks, so it wasn't saved.")
    const issues = model.uploadFailureIssues(err)
    expect(issues[0]).toBe("paper: There is no such paper.")
    expect(issues[1].length).toBeLessThanOrEqual(200)
    expect(issues[1].endsWith("…")).toBe(true)
    expect(issues.length).toBe(5)
  })

  it("keeps the specific copy alone for a known reason, and has no issues otherwise", () => {
    const issues = [{ message: "Server words." }]
    expect(model.uploadFailureIssues(apiError(422, { code: "invalid", reason: "pdf_active", issues }))).toEqual([])
    expect(model.uploadFailureIssues(apiError(409, { code: "draft_exists", issues }))).toEqual([])
    expect(model.uploadFailureIssues(apiError(422, { code: "invalid" }))).toEqual([])
    expect(model.uploadFailureIssues(new Error("x"))).toEqual([])
  })

  const cases: [string, number, Record<string, unknown>, RegExp][] = [
    ["pdf_embedded", 422, { code: "invalid", reason: "pdf_embedded" }, /files attached inside it/],
    ["pdf_active", 422, { code: "invalid", reason: "pdf_active" }, /scripts or actions/],
    ["pdf_too_complex", 422, { code: "invalid", reason: "pdf_too_complex" }, /too complex/],
    ["zip_not_accepted", 422, { code: "invalid", reason: "zip_not_accepted" }, /ZIP/],
    ["busy_retry", 503, { code: "busy_retry" }, /busy/],
    ["upload_incomplete", 409, { code: "upload_incomplete" }, /Not all of this file arrived/],
    ["upload_exists", 409, { code: "upload_exists" }, /already uploaded/],
    ["too_large", 413, { code: "too_large" }, /over 100 MB/],
    ["not_found", 404, { code: "not_found" }, /expired/],
  ]
  it.each(cases)("says %s in plain words", (_code, status, detail, words) => {
    const message = model.uploadFailureMessage(apiError(status, detail))
    expect(message).toMatch(words)
    expect(message).not.toMatch(/SECRET|_/)
  })

  it("gives a server zip_empty no words of its own: the browser plan says an empty ZIP itself", () => {
    const generic = model.uploadFailureMessage(apiError(422, { code: "invalid", reason: "something_new" }))
    expect(model.uploadFailureMessage(apiError(422, { code: "invalid", reason: "zip_empty" }))).toBe(generic)
  })

  it("leaves a zip_not_accepted file out of the queue as not saved", () => {
    const err = apiError(422, { code: "invalid", reason: "zip_not_accepted" })
    expect(model.uploadRetryable(err)).toBe(false)
    expect(model.uploadFailureMessage(err)).not.toMatch(/try/i)
  })

  it("gives each refusal its own words", () => {
    const messages = cases.map(([, status, detail]) => model.uploadFailureMessage(apiError(status, detail)))
    expect(new Set(messages).size).toBe(cases.length)
  })

  // A refusal the server checked comes back the same however often it is sent.
  it.each([
    ["pdf_embedded", 422, { code: "invalid", reason: "pdf_embedded" }],
    ["pdf_active", 422, { code: "invalid", reason: "pdf_active" }],
    ["pdf_too_complex", 422, { code: "invalid", reason: "pdf_too_complex" }],
    ["zip_empty", 422, { code: "invalid", reason: "zip_empty" }],
    ["zip_not_accepted", 422, { code: "invalid", reason: "zip_not_accepted" }],
    ["too_large", 413, { code: "too_large" }],
    ["upload_exists", 409, { code: "upload_exists" }],
    ["object_conflict", 409, { code: "object_conflict" }],
    ["draft_exists", 409, { code: "draft_exists" }],
  ] as const)("offers no retry after %s", (_code, status, detail) => {
    expect(model.uploadRetryable(apiError(status, detail))).toBe(false)
  })

  it.each([
    ["busy_retry", 503, { code: "busy_retry" }],
    ["upload_incomplete", 409, { code: "upload_incomplete" }],
    ["not_found", 404, { code: "not_found" }],
    ["no answer", 0, {}],
  ] as const)("offers a retry after %s", (_code, status, detail) => {
    expect(model.uploadRetryable(apiError(status, detail))).toBe(true)
  })

  it("offers no retry for a file the browser refused before sending", async () => {
    const { CorpusUploadError } = await import("@/lib/corpusUpload")
    expect(model.uploadRetryable(new CorpusUploadError("unsupported_type"))).toBe(false)
    expect(model.uploadRetryable(new CorpusUploadError("upload_failed"))).toBe(true)
  })
})

describe("writes stay in the environment they began in", () => {
  let calls: string[]
  const signedIn = { accessToken: "synthetic.token", refreshToken: null, userId: "u1", role: "platform_admin" }
  const item = () => ({ id: "p1", file: new File(["x"], "9001_s24_qp_12.pdf"), from: null, label: "9001_s24_qp_12.pdf", kind: "question_paper" as const, paper: null, noPaper: true, refusal: null })
  let upload: ReturnType<typeof vi.fn<() => Promise<string>>>
  beforeEach(async () => {
    calls = []
    upload = vi.fn(async () => "uploaded")
    const storage = await import("@/lib/auth/storage")
    storage.setSession(signedIn, "staging")
    storage.setSession(signedIn, "production")
    vi.stubGlobal("fetch", async (url: string) => {
      calls.push(String(url))
      return new Response("{}", { status: 201, headers: { "Content-Type": "application/json" } })
    })
  })
  const writes: [string, () => Promise<unknown>][] = [
    ["publish", () => model.publishIn("staging", { requestId: "r1", drafts: [{ id: "d1", revision: 1 }] })],
    ["discard", () => model.discardIn("staging", { id: "d1", revision: 1 })],
    ["rollback", () => model.rollbackIn("staging", "c1", { requestId: "r1" })],
    ["an import check", () => model.importIn("staging", "exam_dates", { format: "csv", content: "a" })],
    ["an import", () => model.importIn("staging", "exam_dates", { format: "csv", content: "a" }, "c".repeat(64))],
    ["an upload", () => model.uploadPlanIn("staging", [item()], upload)],
  ]

  it.each(writes)("%s goes to staging", async (_name, write) => {
    await write()
    if (calls.length === 0) expect(upload).toHaveBeenCalledOnce()
    for (const url of calls) expect(url).toContain("/api/staging/")
  })

  it.each(writes)("%s sends nothing once the admin has switched", async (_name, write) => {
    adminEnv.setAdminEnv("production")
    await expect(write()).rejects.toBeInstanceOf(model.EnvironmentMovedError)
    expect(calls).toEqual([])
    expect(upload).not.toHaveBeenCalled()
  })

  it("names a switch as its own outcome: nothing was sent, so no retry", () => {
    const moved = new model.EnvironmentMovedError()
    expect(model.outcomeOf(moved)).toBe("moved")
    expect(model.outcomeOf(new Error("lost"))).toBe("uncertain")
    for (const problem of [model.publishProblem(moved), model.rollbackProblem(moved)]) {
      expect(problem.retry).toBe(false)
      expect(problem.message).toMatch(/switched/i)
      expect(problem.message).toMatch(/nothing was sent/i)
    }
  })
})

describe("the review's publish controls", () => {
  it("offer to try an unanswered publish again even when the drafts did not load", () => {
    expect(model.showsPublishControls({ loaded: false, drafts: 0, uncertain: true })).toBe(true)
    expect(model.showsPublishControls({ loaded: false, drafts: 0, uncertain: false })).toBe(false)
    expect(model.showsPublishControls({ loaded: true, drafts: 0, uncertain: false })).toBe(false)
    expect(model.showsPublishControls({ loaded: true, drafts: 2, uncertain: false })).toBe(true)
  })
})

describe("after a save that got no answer", () => {
  const body = { op: "upsert" as const, key: KEY, payload: { ...LIVE, maxMark: 60 }, baseSha256: HASH, origin: "admin" as const }
  const pending = (over: Record<string, unknown> = {}) => ({ id: "d1", op: "upsert", revision: 1, payload: { ...LIVE, maxMark: 60 }, ...over })

  it("reads draft_exists as the earlier save having landed only when the draft holds what was sent", () => {
    const lost = { err: apiError(0), body }
    // Key order is the server's own; the values are what count.
    const reordered = { maxMark: 60, ...KEY, thresholds: { A: 37, "A*": 44 }, verified: false, sourceUrl: "https://example.org/sample.pdf" }
    expect(model.savedEarlier(lost, apiError(409, { code: "draft_exists", draft: pending({ payload: reordered }) }))).toBe(true)
    expect(model.savedEarlier(null, apiError(409, { code: "draft_exists", draft: pending() }))).toBe(false)
    expect(model.savedEarlier({ err: apiError(422, { code: "invalid", issues: [] }), body }, apiError(409, { code: "draft_exists", draft: pending() }))).toBe(false)
    expect(model.savedEarlier(lost, apiError(409, { code: "row_changed", current: null }))).toBe(false)
  })

  it("never claims another admin's draft as this one's", () => {
    const lost = { err: apiError(0), body }
    expect(model.savedEarlier(lost, apiError(409, { code: "draft_exists", draft: null }))).toBe(false)
    expect(model.savedEarlier(lost, apiError(409, { code: "draft_exists" }))).toBe(false)
    expect(model.savedEarlier(lost, apiError(409, { code: "draft_exists", draft: pending({ payload: { ...LIVE, maxMark: 61 } }) }))).toBe(false)
    expect(model.savedEarlier(lost, apiError(409, { code: "draft_exists", draft: pending({ op: "delete", payload: null }) }))).toBe(false)
    expect(model.savedEarlier({ err: apiError(0), body: { ...body, op: "delete" as const, payload: undefined } }, apiError(409, { code: "draft_exists", draft: pending({ op: "delete", payload: null }) }))).toBe(true)
    // A removal is not the save of a row, even where both carry no values.
    expect(model.savedEarlier({ err: apiError(0), body: { ...body, op: "delete" as const, payload: undefined } }, apiError(409, { code: "draft_exists", draft: pending({ payload: null }) }))).toBe(false)
  })
})

describe("why an import was refused", () => {
  it("shows the server's own issues for invalid", () => {
    const problem = model.importProblem(apiError(422, { code: "invalid", issues: [{ row: 3, field: "examDate", message: "A draft is already pending", level: "error" }] }))
    expect(problem.issues).toEqual(["Row 3: examDate: A draft is already pending"])
    expect(problem.message).not.toMatch(/couldn't read/i)
  })

  it("says it couldn't read the file only when the server gave no issues", () => {
    expect(model.importProblem(apiError(422, { code: "invalid" })).message).toMatch(/couldn't read/i)
    expect(model.importProblem(apiError(409, { code: "preview_stale" })).message).toMatch(/check it again/i)
    expect(model.importProblem(new model.EnvironmentMovedError()).message).toMatch(/switched/i)
  })
})

describe("a stopped upload", () => {
  it("says it may have been saved once every byte was sent", () => {
    const stopped = new DOMException("stopped", "AbortError")
    expect(model.stoppedMessage(true)).toMatch(/may have been saved/i)
    expect(model.stoppedMessage(true)).toMatch(/review/i)
    expect(model.stoppedMessage(false)).toMatch(/wasn't saved/i)
    expect(stopped.name).toBe("AbortError")
  })
})

describe("leaving while a write is on its way", () => {
  it("says a save is still being sent, and offers no discard", () => {
    const asked = model.leaveQuestion("save")
    expect(asked.question).toMatch(/^Your save is still being sent/)
    expect(asked.question).toMatch(/won't cancel it/)
    expect(`${asked.stayLabel} ${asked.leaveLabel}`).not.toMatch(/Discard/i)
  })

  it("says a discard is still being sent", () => {
    expect(model.leaveQuestion("discard").question).toMatch(/still being discarded/)
  })

  it("asks to discard only typed changes", () => {
    expect(model.leaveQuestion(null)).toEqual({ question: "You have changes that aren't saved. Discard them?", stayLabel: "Keep editing", leaveLabel: "Discard changes" })
  })

  it("after leaving, a save that landed says it was saved", () => {
    expect(model.leftSaveToast(null).title).toBe("Saved as a draft")
  })

  it("after leaving, a save with no answer or a refusal never claims it was saved or discarded", () => {
    for (const err of [apiError(0), apiError(503, { code: "busy_retry" }), apiError(409, { code: "row_changed", current: null }), apiError(422, { code: "invalid", issues: [] })]) {
      const toast = model.leftSaveToast(err)
      expect(`${toast.title} ${toast.description}`).not.toMatch(/Saved as a draft|discard/i)
      expect(toast.title).toMatch(/couldn't confirm/)
    }
  })
})

describe("a publish that got no answer outlives the review", () => {
  const body = { requestId: "11111111-1111-4111-8111-111111111111", drafts: [{ id: "d1", revision: 2 }], reason: "sample" }
  let client: import("@tanstack/react-query").QueryClient
  beforeEach(async () => {
    const { QueryClient } = await import("@tanstack/react-query")
    client = new QueryClient()
  })

  it("keeps the request when the answer never came", () => {
    model.settlePublish(client, body, apiError(503, { code: "busy_retry" }))
    expect(model.unansweredPublish(client)).toEqual(body)
    model.settlePublish(client, body, apiError(0))
    expect(model.unansweredPublish(client)).toEqual(body)
  })

  it("forgets it once the server answered either way", () => {
    model.settlePublish(client, body, apiError(0))
    model.settlePublish(client, body, null)
    expect(model.unansweredPublish(client)).toBeNull()
    model.settlePublish(client, body, apiError(0))
    model.settlePublish(client, body, apiError(409, { code: "draft_changed", drafts: [] }))
    expect(model.unansweredPublish(client)).toBeNull()
  })

  // In a browser an unwatched query goes after five minutes; node never collects, so read what it asks for.
  it("is not collected while nothing watches it", () => {
    model.settlePublish(client, body, apiError(0))
    const [query] = client.getQueryCache().getAll()
    expect(query.options.gcTime).toBe(Infinity)
  })

  it("is never refetched by a reference refresh", async () => {
    model.settlePublish(client, body, apiError(0))
    await client.invalidateQueries({ queryKey: ["admin", "reference"] })
    expect(model.unansweredPublish(client)).toEqual(body)
  })
})
