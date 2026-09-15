import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import { stripComments } from "./support/jsxSource"

/*
 * Task 2 (D1b) · `StickerBadge`, the achievements kit primitive.
 * Source-text checks: the component has no render-time branching complex
 * enough to warrant mounting it, and the properties under test (the hallmark
 * stamp, the radius, the rotation gating) are all structural facts about the
 * source rather than DOM output.
 */

const PATH = fileURLToPath(
  new URL("../../src/components/ui/sticker-badge.tsx", import.meta.url),
)
const RAW = readFileSync(PATH, "utf8")
const SOURCE = stripComments(RAW)

describe("sticker-badge.tsx", () => {
  it("carries the hallmark pre-emit critique stamp", () => {
    expect(RAW).toMatch(
      /Hallmark · pre-emit critique: P([1-5]) H([1-5]) E([1-5]) S([1-5]) R([1-5]) V([1-5])/,
    )
  })

  it("uses rounded-sm, never rounded-full", () => {
    expect(SOURCE).toMatch(/rounded-sm/)
    expect(SOURCE).not.toMatch(/rounded-full/)
  })

  it("only references a rotation class inside the decorative branch", () => {
    // The rotation lookup table appears once, and only the `decorative &&`
    // conditional wires it into the rendered className — so every
    // `rotate-` occurrence in the source must sit on a line that also
    // mentions `decorative` or the table itself.
    const rotationLines = SOURCE.split("\n").filter((line) => /-?rotate-[12]/.test(line))
    expect(rotationLines.length).toBeGreaterThan(0)
    for (const line of rotationLines) {
      expect(line.includes("decorative") || line.includes("ROTATIONS")).toBe(true)
    }
  })

  it("does not apply a rotation class when decorative is false or omitted", () => {
    expect(SOURCE).toMatch(/decorative\s*&&\s*stickerRotation/)
  })

  it("picks subject_mastery's fill from the subject's own tone, not a fixed pastel", () => {
    // §3.8 reserves every pastel to a subject one-for-one — a hardcoded
    // "subject_mastery: bg-pastel-X" would collide with whichever subject
    // owns X. `subjectToneForCode` (the same lookup `SubjectTag` uses) is
    // the only sanctioned way to pick a subject's colour.
    expect(SOURCE).toMatch(/subjectToneForCode/)
  })

  it("gives weekly_top3 and comeback a semantic wash, not a subject pastel", () => {
    // §3.8 spends all six pastels on subjects, so the two subject-less kinds
    // must not hardcode any `--pastel-*` token — they reach for `toneFill`'s
    // semantic tones instead, which sit in a different token family (§3.6)
    // and can never collide with a subject's identity.
    expect(SOURCE).toMatch(/toneFill\(\s*"ok"\s*\)/)
    expect(SOURCE).toMatch(/toneFill\(\s*"info"\s*\)/)
    expect(SOURCE).not.toMatch(/bg-pastel-\w+ text-pastel-\w+-ink/)
  })

  it("cites §3.5 for the pastel wash pairs, not §3.7", () => {
    expect(RAW).toMatch(/§3\.5/)
  })

  it("renders no em-dash (comments may use one; rendered copy may not)", () => {
    expect(SOURCE).not.toContain("—")
  })

  it("never calls Math.random for its rotation (a fixed table only)", () => {
    expect(SOURCE).not.toMatch(/Math\.random/)
  })

  it("renders earnedAt as an absolute date, not a relative one", () => {
    // `earnedAt` is the underlying event's date, not detection time (see
    // `achievement_repo.py`'s `_insert_if_new` docstring) — a badge detected
    // today for an event six months ago must not read "6 months ago".
    expect(SOURCE).toMatch(/shortDate\(earnedAt\)/)
    expect(SOURCE).not.toMatch(/relativeTime/)
  })
})
