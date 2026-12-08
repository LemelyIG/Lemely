import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

const src = (p: string) => readFileSync(join(import.meta.dirname, "..", "..", "src", p), "utf8")

/**
 * A screen's entrance animation that keeps a `transform` in effect after it ends (`both` or
 * `forwards` fill) makes `.lm-screen` the containing block of every `position: fixed`
 * descendant. The scanner camera, the crop editor and the drop veil then size to a screen whose
 * in-flow height is 0 and collapse to a blank page on phones (L6 re-review C1).
 */
describe(".lm-screen entrance", () => {
  const css = src("index.css")
  const rule = css.match(/\n\.lm-screen \{([^}]*)\}/)?.[1] ?? ""

  it("finds the rule", () => {
    expect(rule).toContain("animation:")
  })

  it("keeps no transform once it has finished", () => {
    const fill = rule.match(/animation:[^;]*/)?.[0] ?? ""
    expect(fill).not.toMatch(/\b(both|forwards)\b/)
  })

  it("animates a transform, so the fill mode is what keeps it from trapping fixed children", () => {
    const keyframes = css.match(/@keyframes lm-in \{[\s\S]*?\n\}/)?.[0] ?? ""
    expect(keyframes).toContain("transform")
  })
})

describe("full-viewport scan overlays", () => {
  it.each([
    ["ScannerCamera", "components/scan/ScannerCamera.tsx"],
    ["FixCrop", "components/scan/FixCrop.tsx"],
    ["DropVeil", "components/scan/DropVeil.tsx"],
  ])("%s renders into document.body, whatever its screen's ancestors do", (_name, file) => {
    const text = src(file)
    expect(text).toContain("OverlayPortal")
  })

  it("OverlayPortal portals to document.body", () => {
    const text = src("components/scan/OverlayPortal.tsx")
    expect(text).toMatch(/createPortal\([^)]*document\.body/s)
  })
})
