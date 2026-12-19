import { readFileSync, readdirSync, statSync } from "node:fs"
import { join } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { StaticRouter } from "react-router-dom"
import { afterEach, describe, expect, it, vi } from "vitest"
import { DropVeil } from "@/components/scan/DropVeil"
import { DropZone } from "@/components/scan/DropZone"
import { FixCrop } from "@/components/scan/FixCrop"
import { PagesReview } from "@/components/scan/PagesReview"
import { MarkClassSet } from "@/portals/teacher/home/MarkClassSet"
import { TeacherSetup } from "@/portals/teacher/home/TeacherSetup"
import { uploadSheetTitle } from "@/components/scan/UploadSheet"
import { initialCapture, type CapturedPage } from "@/lib/scan/captureModel"
import { stripComments } from "./support/jsxSource"

/*
 * One input rule for the whole scan flow: a coarse pointer (phone, tablet) gets the camera and
 * a plain file picker and never a drop target; a fine pointer (desktop, even a narrow window)
 * gets the drop target and never a camera. The rule lives in lib/scan/entryMode.ts.
 */
function pointer(coarse: boolean): void {
  vi.stubGlobal("window", { matchMedia: (q: string) => ({ matches: q === "(pointer: coarse)" ? coarse : false, addEventListener: () => undefined, removeEventListener: () => undefined }) })
}
afterEach(() => vi.unstubAllGlobals())

const noop = (): void => undefined
const page: CapturedPage = { id: "p1", url: "blob:p1", originalUrl: "blob:p1", sourceWidth: 100, sourceHeight: 140, quad: null, issue: null, edge: null, crop: null }
const html = (node: Parameters<typeof renderToStaticMarkup>[0]): string => renderToStaticMarkup(node)

const dropZone = (role: "student" | "teacher"): string =>
  html(createElement(DropZone, { role, onFiles: noop, onPickScheme: noop, schemeName: null, error: null }))

describe("mobile (coarse pointer): no drag and drop", () => {
  it.each(["student", "teacher"] as const)("%s picker has no drop wording and no drop outline", (role) => {
    pointer(true)
    const out = dropZone(role)
    expect(out).not.toMatch(/drop|drag/i)
    expect(out).not.toContain("outline-dashed")
    expect(out).toContain("Choose files")
  })

  it("never shows the drop veil", () => {
    pointer(true)
    expect(html(createElement(DropVeil, { show: true, onDropFiles: noop }))).toBe("")
  })
})

describe("desktop (fine pointer): the drop target stays", () => {
  it.each(["student", "teacher"] as const)("%s drop zone invites a drop", (role) => {
    pointer(false)
    expect(dropZone(role)).toMatch(/Drop /)
  })

  it("shows the drop veil", () => {
    pointer(false)
    expect(html(createElement(DropVeil, { show: true, onDropFiles: noop }))).toContain("Drop to start marking")
  })
})

describe("teacher home: the same rule", () => {
  const card = (): string => html(createElement(MarkClassSet, { lastUpload: null, onFiles: noop }))
  const setup = (): string => html(createElement(StaticRouter, { location: "/" }, createElement(TeacherSetup, { progress: { created: true, uploaded: false, reviewed: false, done: 1, complete: false }, firstClass: null, unlocks: [], onFiles: noop })))

  it("Mark papers card has no drop wording on a phone and keeps it on a desktop", () => {
    pointer(true)
    expect(card()).not.toMatch(/drop|drag/i)
    expect(card()).toContain("Upload papers")
    pointer(false)
    expect(card()).toContain("Drop papers anywhere on this page")
  })

  it("setup checklist has no drop wording on a phone and keeps it on a desktop", () => {
    pointer(true)
    expect(setup()).not.toMatch(/drop them|drag/i)
    pointer(false)
    expect(setup()).toContain("or drop them anywhere on this page")
  })
})

describe("desktop (fine pointer): no camera anywhere", () => {
  const fix = (): string => html(createElement(FixCrop, { page, pageNo: 1, onSave: noop, onRetake: noop, onDelete: noop, onBack: noop }))
  const review = (issue: CapturedPage["issue"]): string =>
    html(createElement(PagesReview, { capture: { ...initialCapture, pages: [{ ...page, issue, edge: issue ? "top" : null }] }, onBack: noop, onEdit: noop, onRemove: noop, onAddPage: noop, onNext: noop, onMove: noop, onSort: noop, onUnsort: noop, onPlace: noop }))

  it("Fix crop offers no Retake", () => {
    pointer(false)
    expect(fix()).not.toContain("Retake")
  })

  it("Fix crop keeps Retake on a phone", () => {
    pointer(true)
    expect(fix()).toContain("Retake")
  })

  it("Your pages never says retake", () => {
    pointer(false)
    expect(review("blurry")).not.toMatch(/retake/i)
  })

  it("names the add sheet for the device, never as a phone", () => {
    expect(uploadSheetTitle(false)).not.toMatch(/phone|camera|photo/i)
    expect(uploadSheetTitle(true)).toBe("Add your paper")
  })
})

/* The rule is kept in one helper: no other file in the flow reads the pointer itself. */
describe("one helper owns the rule", () => {
  const SRC = join(import.meta.dirname, "..", "..", "src")
  function walk(dir: string, out: string[] = []): string[] {
    for (const name of readdirSync(dir)) {
      const p = join(dir, name)
      if (statSync(p).isDirectory()) walk(p, out)
      else if (/\.tsx?$/.test(name)) out.push(p)
    }
    return out
  }
  const FLOW = [join(SRC, "components", "scan"), join(SRC, "portals", "student", "screens", "CorrectPaper.tsx"), join(SRC, "portals", "teacher", "screens", "upload"), join(SRC, "portals", "student", "shell.tsx"), join(SRC, "portals", "teacher", "home", "MarkClassSet.tsx"), join(SRC, "portals", "teacher", "home", "TeacherSetup.tsx")]
  const files = FLOW.flatMap((p) => (statSync(p).isDirectory() ? walk(p) : [p]))

  it.each(files.map((f) => [f.slice(SRC.length + 1), f]))("%s asks the helper, not the media query", (_n, f) => {
    const src = stripComments(readFileSync(f, "utf8"))
    // ScannerCamera's landscape hint is a camera-only concern and is not an input rule.
    if (f.endsWith("ScannerCamera.tsx")) return
    // StudentPicker chooses a sheet or a popover from the viewport width: a layout rule, not an input rule.
    if (f.endsWith("StudentPicker.tsx")) return
    expect(src).not.toMatch(/\(pointer:|\bmatchMedia\b/)
    expect(src).not.toMatch(/innerWidth|useMediaQuery/)
  })
})
