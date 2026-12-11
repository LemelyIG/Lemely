import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { stripComments } from "./support/jsxSource"

const ROOT = join(import.meta.dirname, "..", "..")
const read = (p: string) => stripComments(readFileSync(join(ROOT, p), "utf8"))

describe("LedgerSheet.tsx", () => {
  const source = read("src/portals/teacher/papers/LedgerSheet.tsx")

  it("gates the regrade on a regrade estimate for the paper", () => {
    expect(source).toContain('action: "regrade"')
    expect(source).toMatch(/<EstimateRange[\s\S]*?gate=\{regradeGate\}/)
    expect(source).toContain("disabled={regrade.isPending || regradeGate.block !== null}")
    expect(source).toContain("!parseUsageBlock(regrade.error)")
  })

  it("refreshes the meter after it", () => {
    expect(source).toContain("invalidateUsage(")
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

describe("LedgerSheet.tsx accessibility and copy", () => {
  const source = read("src/portals/teacher/papers/LedgerSheet.tsx")

  it("fits the estimate notice under the h1 with a level-2 heading", () => {
    expect(source.match(/headingLevel=\{2\}/g)?.length ?? 0).toBe(1)
  })

  it("does not call a blocked regrade a pause", () => {
    expect(source).toContain("Regrade unavailable")
    expect(source).not.toContain("Marking paused")
  })
})
