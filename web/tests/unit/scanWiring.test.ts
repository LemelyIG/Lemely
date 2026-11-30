import { readFileSync } from "node:fs"
import { join } from "node:path"
import { afterEach, describe, expect, it, vi } from "vitest"
import { subscribePointer } from "@/lib/scan/entryMode"
import { stripComments } from "./support/jsxSource"

const SRC = join(__dirname, "..", "..", "src")
const read = (...p: string[]): string => stripComments(readFileSync(join(SRC, ...p), "utf8"))

afterEach(() => vi.unstubAllGlobals())

describe("subscribePointer follows the pointer", () => {
  it("re-subscribes to the coarse query, and unsubscribes on cleanup", () => {
    const add = vi.fn(); const remove = vi.fn()
    vi.stubGlobal("window", { matchMedia: () => ({ matches: false, addEventListener: add, removeEventListener: remove }) })
    const onChange = vi.fn()
    const off = subscribePointer(onChange)
    expect(add).toHaveBeenCalledWith("change", onChange)
    off()
    expect(remove).toHaveBeenCalledWith("change", onChange)
  })
})

describe("screens draw from the one rule", () => {
  const student = read("portals", "student", "screens", "CorrectPaper.tsx")
  const teacher = read("portals", "teacher", "screens", "upload", "MarkPapers.tsx")

  it("student: step comes from visibleStep, camera screen only on that step", () => {
    expect(student).toMatch(/const step = visibleStep\(flow\.step, camera, capture\.pages\.length\)/)
    expect(student).not.toMatch(/flow\.step === "camera"/)
    expect(student).toMatch(/switch \(step\) \{\s*case "camera":[\s\S]*?<ScannerCamera\b/)
  })

  it("student: Add page asks addPageTarget; missing pages asks missingPagesTarget", () => {
    expect(student).toMatch(/addPageTarget\(camera\) === "camera" \? send\(\{ type: "add_page" \}\) : setSheetOpen\(true\)/)
    expect(student).toMatch(/missingPagesTarget\(Boolean\(flow\.file\)\) === "choose_file"/)
  })

  it("student: Mark without them is the confirm handler, never back", () => {
    expect(student).toMatch(/onConfirm=\{\(\) => \{\s*if \(flow\.paperId\) stashThumbs[\s\S]*?navigate\(`\/student\/correct\/\$\{flow\.paperId\}`/)
    expect(student).toMatch(/canAddPages=\{!flow\.file\}/)
  })

  it("teacher: pages and crop are not gated on the mode, only the camera is", () => {
    expect(teacher).toMatch(/const step = teacherStep\(phoneStep, camera, capture\.pages\.length\)/)
    expect(teacher).not.toMatch(/mode === "camera" && phoneStep === "(pages|crop)"/)
    expect(teacher).toMatch(/addPageTarget\(camera\) === "camera" \? setPhoneStep\("camera"\) : photosInput\.current\?\.click\(\)/)
  })

  it("the page-wide drag listener never runs on a touch screen", () => {
    expect(read("components", "scan", "DropVeil.tsx")).toMatch(/const active = enabled && !touch/)
    for (const f of ["MarkClassSet.tsx", "TeacherSetup.tsx"]) expect(read("portals", "teacher", "home", f)).toMatch(/if \(touch\) return blockFileNavigation\(\)/)
  })

  it("Retake shows only where there is a camera", () => {
    expect(read("components", "scan", "FixCrop.tsx")).toMatch(/touch \? <button[^>]*onClick=\{onRetake\}>/)
  })
})
