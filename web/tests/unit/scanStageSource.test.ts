import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { stripComments } from "./support/jsxSource"

/*
 * Source-text gates (vitest runs in node, no DOM) for the dark photo stages:
 * the Fix crop handles must use valid ARIA, and both full-screen photo stages
 * must pin their surface with `.photo-stage` so dark theme cannot turn the
 * inverse surface pale behind the photo.
 */
const SCAN = join(import.meta.dirname, "..", "..", "src", "components", "scan")
const read = (name: string): string => stripComments(readFileSync(join(SCAN, name), "utf8"))

describe("FixCrop corner handles", () => {
  const src = read("FixCrop.tsx")

  it("does not claim role=slider without the required value attributes", () => {
    const sliderWithoutValue = src.includes('role="slider"') && !src.includes("aria-valuenow")
    expect(sliderWithoutValue).toBe(false)
  })

  it("names each handle as a button with a role description and keyboard hint", () => {
    expect(src).toContain('role="button"')
    expect(src).toContain("aria-roledescription=")
    expect(src).toContain('aria-describedby="crop-corner-hint"')
    expect(src).toContain('id="crop-corner-hint"')
  })
})

describe("photo stages", () => {
  it.each(["FixCrop.tsx", "ScannerCamera.tsx"])("%s root pins the dark photo stage", (name) => {
    expect(read(name)).toMatch(/className="photo-stage fixed inset-0[^"]*bg-inverse-surface/)
  })

  it("CameraStateScreen pins it too, since it paints white text on the inverse surface", () => {
    expect(read("CameraStateScreen.tsx")).toMatch(/photo-stage \$\{frame\}[^`]*bg-inverse-surface/)
  })
})
