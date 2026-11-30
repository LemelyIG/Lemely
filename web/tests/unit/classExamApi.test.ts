import { afterEach, describe, expect, it, vi } from "vitest"
import { classExamKeys, classExamPaths, downloadExamMarks, marksFileName } from "@/lib/classExamApi"

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), fetchBlobUrl: vi.fn(async () => "blob:x") }))

describe("classExamPaths", () => {
  it("builds analytics exam paths with encoded segments", () => {
    expect(classExamPaths.list("c1")).toBe("/classes/c1/analytics/exams")
    expect(classExamPaths.exam("c1", "0580-42-mj-2025")).toBe("/classes/c1/analytics/exams/0580-42-mj-2025")
    expect(classExamPaths.question("c1", "0580-42-mj-2025", "2 a")).toBe(
      "/classes/c1/analytics/exams/0580-42-mj-2025/questions/2%20a",
    )
    expect(classExamPaths.marksCsv("c1", "k")).toBe("/classes/c1/analytics/exams/k/marks.csv")
    expect(classExamPaths.studentPaper("s1", "a1")).toBe("/teacher/students/s1/papers/a1")
  })
})

describe("classExamKeys", () => {
  it("nests every exam key under the class prefix the unshare hooks invalidate", () => {
    const prefix = ["teacher", "class", "c1"]
    expect(classExamKeys.list("c1").slice(0, 3)).toEqual(prefix)
    expect(classExamKeys.exam("c1", "k").slice(0, 3)).toEqual(prefix)
    expect(classExamKeys.question("c1", "k", "2").slice(0, 3)).toEqual(prefix)
    expect(classExamKeys.studentPaper("s1", "a1")).toEqual(["teacher", "student", "s1", "paper", "a1"])
  })
})

describe("marksFileName", () => {
  it("names the CSV after the class, code and session", () => {
    expect(marksFileName("10B", "0580/42", "May/Jun 2025")).toBe("10B 0580-42 May-Jun 2025.csv")
  })
})

describe("marksFileName in other scripts", () => {
  it("keeps Arabic letters and digits, drops only punctuation that is unsafe in a file name", () => {
    expect(marksFileName("الصف 10ب", "0580/42", "May/Jun 2025")).toBe("الصف 10ب 0580-42 May-Jun 2025.csv")
  })

  it("keeps combining marks, so Arabic harakat and Indic vowel signs are not turned into dashes", () => {
    expect(marksFileName("الصَّفّ", "0580/42", "May/Jun 2025")).toBe("الصَّفّ 0580-42 May-Jun 2025.csv")
    expect(marksFileName("कक्षा", "0580/42", "2025")).toBe("कक्षा 0580-42 2025.csv")
  })
})

describe("downloadExamMarks", () => {
  afterEach(() => vi.useRealTimers())
  it("revokes the blob URL after the click has been handled, not in the same tick", async () => {
    vi.useFakeTimers()
    const click = vi.fn()
    const link = { click, remove: vi.fn(), href: "", download: "" }
    vi.stubGlobal("document", { createElement: () => link, body: { appendChild: vi.fn() } })
    const revoke = vi.fn()
    vi.stubGlobal("URL", { ...URL, revokeObjectURL: revoke })
    await downloadExamMarks("c1", "k", "f.csv")
    expect(click).toHaveBeenCalledOnce()
    expect(revoke).not.toHaveBeenCalled()
    vi.runAllTimers()
    expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:x")
    vi.unstubAllGlobals()
  })
})
