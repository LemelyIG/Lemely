import { existsSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

/*
 * Redesign L6 (Task 20): the teacher's camera moved off the Grading console onto Mark papers
 * (`/teacher/upload`), and it now lives only behind `entryMode(...) === "camera"` (a coarse
 * pointer phone). Desktop never gets a camera. This used to pin "Use camera" on Grading; it now
 * pins that the camera is gone from Grading and gated on the phone entry mode in MarkPapers.
 *
 * Source-level checks, the same reason `cameraAutoStart.test.ts` gives: no jsdom here.
 */

const SRC = join(import.meta.dirname, "..", "..", "src")
const read = (...p: string[]) => readFileSync(join(SRC, ...p), "utf8")
const grading = read("portals", "teacher", "screens", "Grading.tsx")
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
    expect(source).toMatch(/entryMode\(/)
    expect(source).toMatch(/mode === "camera" && phoneStep === "camera"[\s\S]*?<ScannerCamera\b/)
  })
  it("keeps pdf-lib out of the screen's own chunk (lazy assemblePages)", () => {
    const source = readFileSync(markPapersPath, "utf8")
    expect(source).toMatch(/await import\("@\/lib\/pdf\/assemblePages"\)/)
    expect(source).not.toMatch(/from\s*"@\/lib\/pdf\/assemblePages"/)
  })
})
