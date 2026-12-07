import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("@/lib/api", async (importActual) => ({
  ...(await importActual<typeof import("@/lib/api")>()),
  request: vi.fn(() => Promise.resolve({})),
}))

import { request } from "@/lib/api"
import { fetchPracticeRun, fetchPracticeSummary, practiceRunPaths, putPracticeFlag } from "@/lib/practiceRunApi"
import { practiceRunKeys, summaryRefetchInterval } from "@/lib/hooks/usePracticeRunApi"

const mocked = vi.mocked(request)

describe("practice run API", () => {
  beforeEach(() => mocked.mockClear())

  it("builds every path under /student/practice/{id} and encodes the question ref", () => {
    expect(practiceRunPaths.run("a1")).toBe("/student/practice/a1/run")
    expect(practiceRunPaths.flag("a1", "q 2")).toBe("/student/practice/a1/questions/q%202/flag")
    expect(practiceRunPaths.summary("a1")).toBe("/student/practice/a1/summary")
  })

  it("has no per-question check route", () => {
    expect(Object.keys(practiceRunPaths).sort()).toEqual(["flag", "run", "summary"])
  })

  it("reads the run and the summary with GET", async () => {
    await fetchPracticeRun("a1")
    await fetchPracticeSummary("a1")
    expect(mocked.mock.calls.map((c) => c[0])).toEqual(["/student/practice/a1/run", "/student/practice/a1/summary"])
    expect(mocked.mock.calls.every((c) => c[1] === undefined)).toBe(true)
  })

  it("passes an abort signal to the run read", async () => {
    const controller = new AbortController()
    await fetchPracticeRun("a1", controller.signal)
    expect(mocked.mock.calls[0]).toEqual(["/student/practice/a1/run", { signal: controller.signal }])
  })

  it("puts a flag", async () => {
    await putPracticeFlag("a1", "q1", true)
    expect(mocked.mock.calls[0]).toEqual([
      "/student/practice/a1/questions/q1/flag",
      { method: "PUT", body: JSON.stringify({ flagged: true }) },
    ])
  })
})

describe("practice run query keys and polling", () => {
  it("keys are scoped by assignment", () => {
    expect(practiceRunKeys.run("a1")).toEqual(["practice", "run", "a1"])
    expect(practiceRunKeys.summary("a1")).toEqual(["practice", "summary", "a1"])
  })

  it("polls the summary only while unmarked", () => {
    expect(summaryRefetchInterval(false)).toBe(4000)
    expect(summaryRefetchInterval(true)).toBe(false)
    expect(summaryRefetchInterval(undefined)).toBe(false)
  })
})
