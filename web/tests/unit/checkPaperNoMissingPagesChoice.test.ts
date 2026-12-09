import { readdirSync, readFileSync, statSync } from "node:fs"
import { join } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { CheckPaper } from "@/components/scan/CheckPaper"
import type { DetectResult } from "@/lib/markingTypes"
import { confirmControl } from "@/lib/marking/viewModel"

/*
 * The "mark a paper without its missing pages" choice is not part of the scan entry: it ships with the
 * missing-pages stack. A check screen for a short scan keeps the one ordinary confirm, says nothing about
 * skipped questions, and no code or copy of that choice is left behind.
 */
const noop = (): void => undefined
const PAPER: DetectResult = {
  schemeSource: "official",
  paper: { subjectCode: "0580", subjectName: "Mathematics", paperNumber: 4, variant: 2, sessionMonth: "May/June", sessionYear: 2024, code: "0580/42", expectedPages: 16 },
}
const short = (): string =>
  renderToStaticMarkup(
    createElement(CheckPaper, {
      detect: PAPER, detecting: false, detectFailed: false, pageCount: 6, thumbs: ["blob:a"], emailVerified: true, starting: false, schemePending: false,
      onRetryDetect: noop, onConfirm: noop, onChange: noop, onUploadScheme: noop, onBack: noop, onDownload: noop,
    }),
  )

const REMOVED_COPY = ["won’t be marked", "Mark without them", "Add missing pages", "Choose a complete file", "or mark without", "mark without them"]

describe("check screen for a scan with pages missing", () => {
  it("keeps the plain note and promises nothing about skipped questions", () => {
    const html = short()
    expect(html).toContain("10 pages are missing from this scan.")
    expect(html).toContain("Go back and add them so every question gets marked.")
    for (const copy of REMOVED_COPY) expect(html).not.toContain(copy)
  })

  it("offers only the ordinary confirm and the change-paper button", () => {
    const labels = [...short().matchAll(/<button[^>]*>([^<]+)<\/button>/g)].map((m) => m[1])
    expect(labels).toEqual(["Yes, mark it", "No, change it"])
  })

  it("the confirm label never turns into a missing-pages label", () => {
    const base = { canConfirm: true, detecting: false, starting: false, emailVerified: true, schemePending: false }
    expect(confirmControl(base).label).toBe("Yes, mark it")
    expect(confirmControl({ ...base, missingPages: 3 } as typeof base).label).toBe("Yes, mark it")
  })
})

describe("nothing of the missing-pages choice is left in the scan entry", () => {
  const ROOT = join(import.meta.dirname, "..", "..")
  function walk(dir: string, out: string[] = []): string[] {
    for (const name of readdirSync(dir)) {
      const p = join(dir, name)
      if (statSync(p).isDirectory()) walk(p, out)
      else if (/\.tsx?$/.test(name)) out.push(p)
    }
    return out
  }
  const files = [...walk(join(ROOT, "src")), ...walk(join(ROOT, "e2e"))]
  const IDENTIFIERS = ["canAddPages", "onAddPages", "missingPagesTarget", "MissingPagesTarget"]

  it.each([...IDENTIFIERS, ...REMOVED_COPY])("%s appears nowhere in src or e2e", (needle) => {
    const hits = files.filter((f) => readFileSync(f, "utf8").includes(needle)).map((f) => f.slice(ROOT.length + 1))
    expect(hits).toEqual([])
  })
})
