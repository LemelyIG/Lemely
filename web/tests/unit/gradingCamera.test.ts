import { existsSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

/*
 * Redesign L6 (Task 20): the teacher's camera moved off the Grading console onto Mark papers
 * (`/teacher/upload`), and it now lives only behind the one input rule (`useCameraAllowed`) (a coarse
 * pointer phone). Desktop never gets a camera. This used to pin "Use camera" on Grading; it now
 * pins that the camera is gone from Grading and gated on the phone entry mode in MarkPapers.
 *
 * Source-level checks, no jsdom here.
 */

const SRC = join(import.meta.dirname, "..", "..", "src")
const read = (...p: string[]) => readFileSync(join(SRC, ...p), "utf8")
const grading = read("portals", "teacher", "papers", "MarkPapersConsole.tsx")
const markPapersPath = join(SRC, "portals", "teacher", "screens", "upload", "MarkPapers.tsx")

describe("Grading.tsx no longer owns a camera", () => {
  it("does not import or mount CameraCapture", () => {
    expect(grading).not.toMatch(/CameraCapture/)
  })
  it("has no 'Use camera' button", () => {
    expect(grading).not.toMatch(/Use camera/)
  })
})

describe("MarkPapers.tsx owns the teacher camera, on phones only", () => {
  it("exists and mounts ScannerCamera only when the entry mode is camera", () => {
    expect(existsSync(markPapersPath)).toBe(true)
    const source = readFileSync(markPapersPath, "utf8")
    // The mode is derived from the one input rule, and the camera step is drawn only through teacherStep(..., camera, ...).
    expect(source).toMatch(/const camera = useCameraAllowed\(\)\s*const mode = camera \? "camera" : "upload"/)
    expect(source).toMatch(/const step = teacherStep\(phoneStep, camera, capture\.pages\.length\)/)
    expect(source).toMatch(/if \(step === "camera"\) \{\s*screen = <ScannerCamera\b/)
  })
  it("keeps pdf-lib out of the screen's own chunk (lazy assemblePages)", () => {
    const source = readFileSync(markPapersPath, "utf8")
    // The screen sends through the shared hook, which is the one place that lazy-loads the PDF assembly.
    expect(source).toMatch(/useNormalisedPages\(/)
    expect(read("lib", "scan", "useNormalisedPages.ts")).toMatch(/await import\("@\/lib\/pdf\/assemblePages"\)/)
    expect(source).not.toMatch(/from\s*"@\/lib\/pdf\/assemblePages"/)
  })
})
