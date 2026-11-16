import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("@/lib/api", () => ({ request: vi.fn(() => Promise.resolve({})) }))

import { request } from "@/lib/api"
import {
  fetchPracticeCheck,
  fetchPracticeRun,
  fetchPracticeSummary,
  postPracticeCheck,
  practiceRunPaths,
  putPracticeFlag,
} from "@/lib/practiceRunApi"
import { CHECK_POLL_MS, checkRefetchInterval, practiceRunKeys, summaryRefetchInterval } from "@/lib/hooks/usePracticeRunApi"

const mocked = vi.mocked(request)

describe("practice run API", () => {
  beforeEach(() => mocked.mockClear())

  it("builds every path under /student/practice/{id} and encodes the question ref", () => {
    expect(practiceRunPaths.run("a1")).toBe("/student/practice/a1/run")
    expect(practiceRunPaths.check("a1", "q 1")).toBe("/student/practice/a1/questions/q%201/check")
    expect(practiceRunPaths.flag("a1", "q2")).toBe("/student/practice/a1/questions/q2/flag")
    expect(practiceRunPaths.summary("a1")).toBe("/student/practice/a1/summary")
  })

  it("reads the run, the check and the summary with GET", async () => {
    await fetchPracticeRun("a1")
    await fetchPracticeCheck("a1", "q1")
    await fetchPracticeSummary("a1")
    expect(mocked.mock.calls.map((c) => c[0])).toEqual([
      "/student/practice/a1/run",
      "/student/practice/a1/questions/q1/check",
      "/student/practice/a1/summary",
    ])
    expect(mocked.mock.calls.every((c) => c[1] === undefined)).toBe(true)
  })

  it("posts a check with both answer fields and puts a flag", async () => {
    await postPracticeCheck("a1", "q1", { answerText: "9.22", workingText: "2a = (6, 8)" })
    await putPracticeFlag("a1", "q1", true)
    expect(mocked.mock.calls[0]).toEqual([
      "/student/practice/a1/questions/q1/check",
      { method: "POST", body: JSON.stringify({ answerText: "9.22", workingText: "2a = (6, 8)" }) },
    ])
    expect(mocked.mock.calls[1]).toEqual([
      "/student/practice/a1/questions/q1/flag",
      { method: "PUT", body: JSON.stringify({ flagged: true }) },
    ])
  })
})

describe("practice run query keys and polling", () => {
  it("keys are scoped by assignment and question", () => {
    expect(practiceRunKeys.run("a1")).toEqual(["practice", "run", "a1"])
    expect(practiceRunKeys.check("a1", "q1")).toEqual(["practice", "run", "a1", "check", "q1"])
    expect(practiceRunKeys.summary("a1")).toEqual(["practice", "summary", "a1"])
  })

  it("polls a check only while it is checking", () => {
    expect(checkRefetchInterval("checking")).toBe(CHECK_POLL_MS)
    expect(checkRefetchInterval("checked")).toBe(false)
    expect(checkRefetchInterval("failed")).toBe(false)
    expect(checkRefetchInterval(undefined)).toBe(CHECK_POLL_MS)
  })

  it("stops polling a check once the query has errored", () => {
    expect(checkRefetchInterval(undefined, true)).toBe(false)
    expect(checkRefetchInterval("checking", true)).toBe(false)
    expect(checkRefetchInterval(undefined, false)).toBe(CHECK_POLL_MS)
  })

  it("polls the summary only while unmarked", () => {
    expect(summaryRefetchInterval(false)).toBe(4000)
    expect(summaryRefetchInterval(true)).toBe(false)
    expect(summaryRefetchInterval(undefined)).toBe(false)
  })
})
