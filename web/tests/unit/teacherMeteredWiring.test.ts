import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { stripComments } from "./support/jsxSource"

const ROOT = join(import.meta.dirname, "..", "..")
const read = (p: string) => stripComments(readFileSync(join(ROOT, p), "utf8"))

describe("MarkPapersConsole.tsx", () => {
  const source = read("src/portals/teacher/papers/MarkPapersConsole.tsx")

  it("gates the upload on a mark_paper estimate", () => {
    expect(source).toContain('action: "mark_paper"')
    expect(source).toMatch(/<EstimateRange[\s\S]*?gate=\{uploadGate\}[\s\S]*?audience="teacher"[\s\S]*?subjectUnknown/)
    expect(source).toContain("if (uploadGate.captureError(err))")
  })

  it("gates the regrade on a regrade estimate for the selected paper", () => {
    expect(source).toContain('action: "regrade"')
    expect(source).toMatch(/<EstimateRange[\s\S]*?gate=\{regradeGate\}/)
    expect(source).toContain("disabled={regrade.isPending || regradeGate.block !== null}")
    expect(source).toContain("!parseUsageBlock(regrade.error)")
  })

  it("refreshes the meter after both", () => {
    expect(source.match(/invalidateUsage\(/g)?.length ?? 0).toBeGreaterThanOrEqual(2)
  })
})

describe("QuizBuilder.tsx", () => {
  const source = read("src/portals/teacher/screens/QuizBuilder.tsx")

  it("treats bank generation as free: no estimate request, button enabled with zero credits", () => {
    expect(source).not.toContain("useMeteredGate")
    expect(source).not.toContain("EstimateRange")
    expect(source).not.toContain("UsageBlockedNotice")
    expect(source).not.toContain("/usage/estimate")
    expect(source).toContain("disabled={!canGenerate || generate.isPending}")
  })
})

describe("MarkPapersConsole.tsx accessibility and copy", () => {
  const source = read("src/portals/teacher/papers/MarkPapersConsole.tsx")

  it("fits both estimate notices under the h1 with level-2 headings", () => {
    expect(source.match(/headingLevel=\{2\}/g)?.length ?? 0).toBe(2)
  })

  it("does not call a blocked regrade a pause", () => {
    expect(source).toContain("Regrade unavailable")
    expect(source).not.toContain("Marking paused")
  })
})
