import { afterEach, describe, expect, it, vi } from "vitest"

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>()
  return { ...actual, request: vi.fn() }
})

import { ApiError, request } from "@/lib/api"
import {
  answerCropPath,
  answerPagePath,
  challengeRefusal,
  getPaperResult,
  paperResultPath,
  sendChallenge,
} from "@/lib/paperResultApi"
import { answerCropUrlFor, paperResultKey, paperResultQuery } from "@/lib/hooks/usePaperResultApi"

const requestMock = vi.mocked(request)

afterEach(() => {
  requestMock.mockReset()
})

describe("paths", () => {
  it("encodes both ids", () => {
    expect(paperResultPath("a/b")).toBe("/attempts/a%2Fb/result")
    expect(answerCropPath("a", "q 1")).toBe("/attempts/a/questions/q%201/crop")
    expect(answerPagePath("a/b", "q 1")).toBe("/attempts/a%2Fb/questions/q%201/page")
  })
})

describe("getPaperResult", () => {
  it("reads the attempt result route", async () => {
    requestMock.mockResolvedValueOnce({ attemptId: "a1" })
    await expect(getPaperResult("a1")).resolves.toEqual({ attemptId: "a1" })
    expect(requestMock).toHaveBeenCalledWith("/attempts/a1/result")
  })
})

describe("sendChallenge", () => {
  it("posts the reason and the tick as JSON", async () => {
    requestMock.mockResolvedValueOnce({ attemptId: "a1" })
    await sendChallenge({
      attemptId: "a1",
      questionResultId: "q1",
      reason: "I wrote the unit on the next line",
      comparedWithScheme: true,
    })
    expect(requestMock).toHaveBeenCalledWith("/attempts/a1/questions/q1/challenge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        reason: "I wrote the unit on the next line",
        comparedWithScheme: true,
      }),
    })
  })
})

describe("challengeRefusal", () => {
  it("reads a 409 refusal body", () => {
    const err = new ApiError(409, "409 Conflict", {
      code: "limit",
      message: "You have used all 3 challenges on this paper.",
    })
    expect(challengeRefusal(err)).toEqual({
      code: "limit",
      message: "You have used all 3 challenges on this paper.",
    })
  })

  it("ignores anything else", () => {
    expect(challengeRefusal(new ApiError(422, "422", "Write at least 40 characters."))).toBeNull()
    expect(challengeRefusal(new ApiError(409, "409", { code: "mystery", message: "x" }))).toBeNull()
    expect(challengeRefusal(new Error("boom"))).toBeNull()
  })
})

describe("query options", () => {
  it("keys by attempt and stays disabled without one", () => {
    expect(paperResultKey("a1")).toEqual(["attempts", "a1", "result"])
    expect(paperResultQuery("a1").enabled).toBe(true)
    expect(paperResultQuery(null).enabled).toBe(false)
    expect(paperResultQuery(undefined).queryKey).toEqual(["attempts", "", "result"])
  })
})

describe("answerCropUrlFor", () => {
  it("only returns a URL fetched for the current answer", () => {
    expect(answerCropUrlFor("a:q1", { key: "a:q1", url: "blob:1" })).toBe("blob:1")
    expect(answerCropUrlFor("a:q2", { key: "a:q1", url: "blob:1" })).toBeNull()
    expect(answerCropUrlFor("a:q1", null)).toBeNull()
  })
})
