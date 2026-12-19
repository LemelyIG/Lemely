import { beforeEach, describe, expect, it, vi } from "vitest"

const request = vi.fn()
const streamActivity = vi.fn()
const uploadWithProgress = vi.fn()
const fetchBlobUrl = vi.fn()
const fetchBlobDownload = vi.fn()
vi.mock("@/lib/api", () => ({ request, streamActivity, uploadWithProgress, fetchBlobUrl, fetchBlobDownload }))

const api = await import("@/lib/markingApi")

describe("markingApi paths", () => {
  beforeEach(() => {
    request.mockReset().mockResolvedValue({})
    streamActivity.mockReset()
    uploadWithProgress.mockReset().mockResolvedValue({ paperId: "p1" })
    fetchBlobUrl.mockReset().mockResolvedValue("blob:x")
    fetchBlobDownload.mockReset().mockResolvedValue({ url: "blob:x", filename: "0580-42-scan.pdf" })
  })

  it("reads progress and opens the events stream with GET", () => {
    void api.getMarkingProgress("a/b")
    expect(request).toHaveBeenCalledWith("/marking/a%2Fb/progress")
    const signal = new AbortController().signal
    api.streamMarkingProgress("p1", signal)
    expect(streamActivity).toHaveBeenCalledWith("/marking/p1/events", { method: "GET", signal })
  })

  it("detects and chooses the paper", () => {
    void api.detectPaper("p1")
    expect(request).toHaveBeenCalledWith("/student/uploads/p1/detect", { method: "POST" })
    const choice = {
      subjectCode: "0580",
      paperNumber: 4,
      variant: 2,
      sessionMonth: "May/June" as const,
      sessionYear: 2025,
    }
    void api.choosePaper("p1", choice)
    expect(request).toHaveBeenLastCalledWith("/student/uploads/p1/paper", {
      method: "PUT",
      body: JSON.stringify(choice),
      headers: { "Content-Type": "application/json" },
    })
  })

  it("removes a replaced scan with DELETE on the upload, never on an attempt", () => {
    void api.discardUpload("a/b")
    expect(request).toHaveBeenLastCalledWith("/student/uploads/a%2Fb", { method: "DELETE" })
  })

  it("uploads with crops, scheme and the idempotency key", async () => {
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" })
    const scheme = new File(["%PDF"], "ms.pdf", { type: "application/pdf" })
    const crops = [
      { page: 1, corners: [[0, 0], [1, 0], [1, 1], [0, 1]] as [number, number][], rotation: 0 as const },
    ]
    await api.uploadStudentScan(scan, { markScheme: scheme, crops, idempotencyKey: "key-12345678" })
    const [path, form, opts] = uploadWithProgress.mock.calls[0]
    expect(path).toBe("/student/uploads")
    expect((form as FormData).get("scan")).toBe(scan)
    expect((form as FormData).get("mark_scheme")).toBe(scheme)
    expect((form as FormData).get("crops")).toBe(JSON.stringify(crops))
    expect(opts.headers).toEqual({ "Idempotency-Key": "key-12345678" })
    await api.uploadTeacherScan(scan, {})
    expect(uploadWithProgress.mock.calls[1][0]).toBe("/papers/upload")
    expect((uploadWithProgress.mock.calls[1][1] as FormData).get("crops")).toBeNull()
  })

  it("fetches the PDF with the name the server gave it, and recent uploads", async () => {
    await expect(api.fetchMarkingPdf("p1")).resolves.toEqual({ url: "blob:x", filename: "0580-42-scan.pdf" })
    expect(fetchBlobDownload).toHaveBeenCalledWith("/marking/p1/pdf")
    void api.getRecentUploads()
    expect(request).toHaveBeenLastCalledWith("/teacher/uploads/recent?limit=10")
  })

  it("sends no Idempotency-Key header and no crops field when none are given", async () => {
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" })
    await api.uploadStudentScan(scan, { crops: [] })
    const [, form, opts] = uploadWithProgress.mock.calls[0]
    expect((form as FormData).get("crops")).toBeNull()
    expect((form as FormData).get("mark_scheme")).toBeNull()
    expect(opts.headers).toBeUndefined()
  })

  it("forwards the scan owner, so a replay after another account signs in is refused", async () => {
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" })
    await api.uploadStudentScan(scan, { ownerId: "student-1" })
    expect(uploadWithProgress.mock.calls[0][2].ownerId).toBe("student-1")
  })

  it("sends a teacher upload's Idempotency-Key and owner like a student's", async () => {
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" })
    await api.uploadTeacherScan(scan, { idempotencyKey: "key-12345678", ownerId: "teacher-1" })
    const opts = uploadWithProgress.mock.calls[0][2]
    expect(opts.headers).toEqual({ "Idempotency-Key": "key-12345678" })
    expect(opts.ownerId).toBe("teacher-1")
    await api.uploadTeacherScan(scan, {})
    expect(uploadWithProgress.mock.calls[1][2].headers).toBeUndefined()
  })

  it("forwards the abort signal and progress callback to uploads", async () => {
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" })
    const signal = new AbortController().signal
    const onProgress = vi.fn()
    await api.uploadTeacherScan(scan, { signal, onProgress })
    expect(uploadWithProgress.mock.calls[0][2]).toEqual({ onProgress, signal })
  })

  it("opens a batch, with or without a shared mark scheme", async () => {
    await api.createBatch()
    expect(request).toHaveBeenLastCalledWith("/papers/batches", { method: "POST" })
    const scheme = new File(["%PDF"], "ms.pdf", { type: "application/pdf" })
    await api.createBatch(scheme)
    const [path, init] = request.mock.calls.at(-1) as [string, { method: string; body: FormData }]
    expect(path).toBe("/papers/batches")
    expect(init.method).toBe("POST")
    expect(init.body.get("mark_scheme")).toBe(scheme)
  })

  it("puts a scan in a batch, and leaves batch_id off when there is none", async () => {
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" })
    await api.uploadTeacherScan(scan, { batchId: "b-1" })
    expect((uploadWithProgress.mock.calls[0][1] as FormData).get("batch_id")).toBe("b-1")
    await api.uploadTeacherScan(scan, {})
    expect((uploadWithProgress.mock.calls[1][1] as FormData).get("batch_id")).toBeNull()
  })

  it("reads a batch, releases it, and lists the students to choose from", () => {
    void api.getBatch("b 1")
    expect(request).toHaveBeenLastCalledWith("/papers/batches/b%201")
    void api.releaseBatch("b1")
    expect(request).toHaveBeenLastCalledWith("/papers/batches/b1/release", { method: "POST" })
    void api.getStudentOptions("p1")
    expect(request).toHaveBeenLastCalledWith("/papers/p1/student-options")
  })

  it("sets a paper's student, or null to decline, retries a cover read and shows a paper again", () => {
    void api.setPaperStudent("p1", "s1")
    expect(request).toHaveBeenLastCalledWith("/papers/p1/student", {
      method: "PUT", body: JSON.stringify({ studentId: "s1" }), headers: { "Content-Type": "application/json" },
    })
    void api.setPaperStudent("p1", null)
    expect(request).toHaveBeenLastCalledWith("/papers/p1/student", {
      method: "PUT", body: JSON.stringify({ studentId: null }), headers: { "Content-Type": "application/json" },
    })
    void api.retryCoverRead("p1")
    expect(request).toHaveBeenLastCalledWith("/papers/p1/cover/retry", { method: "POST" })
    void api.showPaperToStudent("p1")
    expect(request).toHaveBeenLastCalledWith("/papers/p1/show", { method: "POST" })
  })

  it("passes an explicit recent-uploads limit through", () => {
    void api.getRecentUploads(3)
    expect(request).toHaveBeenLastCalledWith("/teacher/uploads/recent?limit=3")
  })
})
