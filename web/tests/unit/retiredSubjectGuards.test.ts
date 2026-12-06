import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

const read = (p: string) => readFileSync(join(import.meta.dirname, "..", "..", p), "utf8")

describe("retired subjects never offer practice or upload", () => {
  it("the practice hub drops retired codes from rows and builder subjects", () => {
    const src = read("src/portals/student/screens/practice/hub/usePracticeHubData.ts")
    expect(src).toMatch(/\.filter\(\(s\) => !isRetiredSubject\(s\.code, reference\)\)/)
  })
  it("a ?subject deep link to a retired subject does not open the set builder", () => {
    const src = read("src/portals/student/screens/practice/PracticeHub.tsx")
    expect(src).toMatch(/subjectCode && !isRetiredSubject\(subjectCode, reference\)/)
  })
  it("the sidebar offers a retired subject only its past papers", () => {
    const src = read("src/portals/student/shell.tsx")
    expect(src).toMatch(/isRetiredSubject\(s\.code, reference\) \? \[\{ id: `\$\{s\.code\}-papers`/)
  })
  it("the all-papers empty state offers no scan or upload for a retired subject", () => {
    const src = read("src/portals/student/screens/AllPapers.tsx")
    expect(src).toMatch(/retired \? \([\s\S]*?\) : \([\s\S]*?emptyTip\(code, name\)/)
  })
})
