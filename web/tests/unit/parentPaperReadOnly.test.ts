import { readFileSync } from "node:fs"
import { describe, expect, it } from "vitest"

const parentScreen = readFileSync("src/portals/parent/screens/ParentPaperResult.tsx", "utf8")
const parentHooks = readFileSync("src/lib/hooks/useParentPaperApi.ts", "utf8")

describe("parent paper screen is read-only", () => {
  it.each([
    "useDeletePaper",
    "SelfReviewPanel",
    "shareResult",
    "useMutation",
    "DeletePaperControl",
    "method: \"POST\"",
    "method: \"PUT\"",
    "method: \"PATCH\"",
    "method: \"DELETE\"",
  ])("never references %s", (needle) => {
    expect(parentScreen).not.toContain(needle)
    expect(parentHooks).not.toContain(needle)
  })

  it("renders the shared body in read-only mode", () => {
    expect(parentScreen).toContain("readOnly")
  })

  it("does not import Binny", () => {
    expect(parentScreen).not.toMatch(/Binny/)
  })
})
