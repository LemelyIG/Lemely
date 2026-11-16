import { describe, expect, it } from "vitest"
import { classExamKeys, classExamPaths, marksFileName } from "@/lib/classExamApi"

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
