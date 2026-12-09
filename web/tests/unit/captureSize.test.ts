import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { CAPTURE_TARGET_PX, encodeWithinBudget, fitToPixelCap, MAX_PAGE_PX, PAGE_BYTE_BUDGET } from "@/lib/scan/captureFrame"

/*
 * A page is never refused for its size or its shape: a capture that is too big is made smaller,
 * with its aspect kept. 16:9 and 9:16 frames (what many phones deliver) pass like 4:3 ones.
 * There is no aspect rule anywhere on the client or the server, and these tests would catch one
 * being added to this path: every shape below must come out with pixels, not a refusal.
 */

const pixels = (s: { width: number; height: number }): number => s.width * s.height
const aspect = (s: { width: number; height: number }): number => s.width / s.height

describe("fitToPixelCap", () => {
  it("leaves a frame under the cap exactly as it is", () => {
    expect(fitToPixelCap(1280, 720)).toEqual({ width: 1280, height: 720 })
    expect(fitToPixelCap(2160, 3840)).toEqual({ width: 2160, height: 3840 })
  })

  it.each([
    ["4:3 12 Mpx", 4032, 3024],
    ["3:4 12 Mpx", 3024, 4032],
    ["16:9 8K", 7680, 4320],
    ["9:16 8K", 4320, 7680],
    ["16:9 4K", 3840, 2160],
    ["a 108 Mpx sensor", 12000, 9000],
    ["an extreme 20:1 strip", 20000, 1000],
    ["an extreme 1:20 strip", 1000, 20000],
  ])("scales %s down to the cap, keeping its shape, and never refuses it", (_name, w, h) => {
    const fitted = fitToPixelCap(w, h)
    expect(fitted).not.toBeNull()
    if (!fitted) return
    expect(pixels(fitted)).toBeLessThanOrEqual(CAPTURE_TARGET_PX)
    expect(fitted.width).toBeGreaterThan(0)
    expect(fitted.height).toBeGreaterThan(0)
    // Whole pixels cannot hold the shape exactly; a pixel either way is all it may drift.
    expect(Math.abs(fitted.width / w - fitted.height / h)).toBeLessThan(1 / Math.min(fitted.width, fitted.height) + 1e-9)
  })

  it("brings a frame that needs shrinking to just under the cap, not far below it", () => {
    const fitted = fitToPixelCap(7680, 4320)
    expect(fitted && pixels(fitted)).toBeGreaterThan(CAPTURE_TARGET_PX * 0.99)
  })

  it("keeps a 12 Mpx 4:3 frame's shape", () => {
    const fitted = fitToPixelCap(4032, 3024)
    expect(fitted && aspect(fitted)).toBeCloseTo(4 / 3, 2)
  })

  it("never lets a cap above the server's page target through", () => {
    const fitted = fitToPixelCap(12000, 9000, 50_000_000)
    expect(fitted && pixels(fitted)).toBeLessThanOrEqual(MAX_PAGE_PX)
  })

  it("is null for a frame with no readable size, not a thrown error", () => {
    expect(fitToPixelCap(0, 0)).toBeNull()
    expect(fitToPixelCap(Number.NaN, 100)).toBeNull()
    expect(fitToPixelCap(-5, 100)).toBeNull()
  })
})

describe("the client's numbers are the server's", () => {
  const py = readFileSync(join(import.meta.dirname, "..", "..", "..", "lemely", "io", "_scan_common.py"), "utf8")
  const number = (name: string): number => {
    const found = new RegExp(`^${name}(?::[^=]+)? *= *([0-9_.]+)`, "m").exec(py)
    if (!found) throw new Error(`${name} not found in _scan_common.py`)
    return Number(found[1].replaceAll("_", ""))
  }

  it("mirrors MAX_PAGE_PX, the page target above which the server scales a page down", () => {
    expect(MAX_PAGE_PX).toBe(number("MAX_PAGE_PX"))
  })

  it("aims under that target", () => {
    expect(CAPTURE_TARGET_PX).toBeLessThanOrEqual(MAX_PAGE_PX)
  })

  it("budgets a page's bytes so a scan of a dozen pages stays under the 25 MB upload cap", () => {
    const upload = readFileSync(join(import.meta.dirname, "..", "..", "..", "lemely", "web", "upload_utils.py"), "utf8")
    const cap = /^MAX_UPLOAD_BYTES *= *(\d+) \* 1024 \* 1024/m.exec(upload)
    expect(cap).not.toBeNull()
    expect(PAGE_BYTE_BUDGET * 12).toBeLessThanOrEqual(Number(cap?.[1]) * 1024 * 1024)
  })
})

describe("encodeWithinBudget", () => {
  const blobOf = (size: number): Blob => new Blob([new Uint8Array(size)], { type: "image/jpeg" })

  it("keeps the first encoding when it fits the budget", async () => {
    const qualities: number[] = []
    const out = await encodeWithinBudget(async (q) => (qualities.push(q), blobOf(1000)), 5000)
    expect(out?.size).toBe(1000)
    expect(qualities).toEqual([0.92])
  })

  it("steps the quality down until the page fits", async () => {
    const sizeAt = (q: number): number => Math.round(q * 10_000)
    const qualities: number[] = []
    const out = await encodeWithinBudget(async (q) => (qualities.push(q), blobOf(sizeAt(q))), 7500)
    expect(out && out.size).toBeLessThanOrEqual(7500)
    expect(qualities.length).toBeGreaterThan(1)
    expect([...qualities].sort((a, b) => b - a)).toEqual(qualities)
  })

  it("settles for the smallest encoding when none fits, rather than refusing the page", async () => {
    const out = await encodeWithinBudget(async (q) => blobOf(Math.round(q * 1_000_000)), 1000)
    expect(out).not.toBeNull()
    expect(out && out.size).toBeGreaterThan(1000)
  })

  it("is null when the browser cannot encode the canvas", async () => {
    expect(await encodeWithinBudget(async () => null, 5000)).toBeNull()
  })
})
