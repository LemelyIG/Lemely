import { beforeEach, describe, expect, it, vi } from "vitest"

const request = vi.fn()
const streamActivity = vi.fn()
const uploadWithProgress = vi.fn()
const fetchBlobUrl = vi.fn()
vi.mock("@/lib/api", () => ({ request, streamActivity, uploadWithProgress, fetchBlobUrl }))

const api = await import("@/lib/markingApi")

describe("markingApi paths", () => {
  beforeEach(() => {
    request.mockReset().mockResolvedValue({})
    streamActivity.mockReset()
    uploadWithProgress.mockReset().mockResolvedValue({ paperId: "p1" })
    fetchBlobUrl.mockReset().mockResolvedValue("blob:x")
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

  it("fetches the PDF and recent uploads", () => {
    void api.fetchMarkingPdf("p1")
    expect(fetchBlobUrl).toHaveBeenCalledWith("/marking/p1/pdf")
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

  it("forwards the abort signal and progress callback to uploads", async () => {
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" })
    const signal = new AbortController().signal
    const onProgress = vi.fn()
    await api.uploadTeacherScan(scan, { signal, onProgress })
    expect(uploadWithProgress.mock.calls[0][2]).toEqual({ onProgress, signal })
  })

  it("passes an explicit recent-uploads limit through", () => {
    void api.getRecentUploads(3)
    expect(request).toHaveBeenLastCalledWith("/teacher/uploads/recent?limit=3")
  })
})
