import { describe, expect, it } from "vitest"
import { FEEDBACK_MAX_LENGTH, feedbackProblems } from "@/portals/teacher/components/HelpFeedbackDialog"

describe("feedbackProblems", () => {
  it("accepts a reply address and a message", () => {
    expect(feedbackProblems("teacher@school.org", "How do I add a class?")).toBeNull()
  })

  it("flags a bad email and an empty message together", () => {
    expect(feedbackProblems("not-an-email", "   ")).toEqual({
      email: expect.any(String),
      message: expect.any(String),
    })
  })

  it("rejects a message over the server limit", () => {
    expect(feedbackProblems("a@b.co", "x".repeat(FEEDBACK_MAX_LENGTH + 1))?.message).toBeTruthy()
    expect(feedbackProblems("a@b.co", "x".repeat(FEEDBACK_MAX_LENGTH))).toBeNull()
  })
})
