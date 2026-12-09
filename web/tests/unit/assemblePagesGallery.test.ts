import { readFileSync } from "node:fs"
import { join } from "node:path"
import { PDFDocument } from "pdf-lib"
import sharp from "sharp"
import { describe, expect, it } from "vitest"

import { assemblePagesToPdf } from "@/lib/pdf/assemblePages"
import { CAPTURE_TARGET_PX } from "@/lib/scan/captureFrame"

import { sharpRaster, toBlob } from "./sharpRaster"

/*
 * A photo picked from the gallery reaches assemblePagesToPdf as the file the phone stored: any size,
 * any accepted format, and sideways when the sensor's frame carries an EXIF turn. Each test below is
 * one of the ways such a photo used to be refused, ruined or silently sent wrong; the fixtures are
 * real encoded images decoded by a real decoder (tests/unit/sharpRaster.ts stands in for the
 * browser's createImageBitmap + canvas), not size-only headers.
 */
const root = join(import.meta.dirname, "..", "..", "..", "lemely")
const py = readFileSync(join(root, "io", "_scan_common.py"), "utf8")
const pyNumber = (name: string): number => {
  const found = new RegExp(`^${name}(?::[^=]+)? *= *([0-9_.]+)`, "m").exec(py)
  if (!found) throw new Error(`${name} not found in _scan_common.py`)
  return Number(found[1].replaceAll("_", ""))
}
const uploadCap = ((): number => {
  const found = /^MAX_UPLOAD_BYTES *= *(\d+) \* 1024 \* 1024/m.exec(readFileSync(join(root, "web", "upload_utils.py"), "utf8"))
  if (!found) throw new Error("MAX_UPLOAD_BYTES not found in upload_utils.py")
  return Number(found[1]) * 1024 * 1024
})()

/** `plan_page_dpi` of lemely/io/_scan_common.py, written out. */
function serverPlan(widthPt: number, heightPt: number): { dpi: number } | "refused" {
  const dpi = pyNumber("EXTRACTION_DPI")
  const px = widthPt * heightPt * (dpi / 72) ** 2
  if (px <= pyNumber("MAX_PAGE_PX")) return { dpi }
  if (px <= pyNumber("MAX_DECODE_PX")) return { dpi: Math.floor(dpi * Math.sqrt(pyNumber("MAX_PAGE_PX") / px)) }
  return "refused"
}

async function pagesOf(file: File): Promise<Array<{ width: number; height: number }>> {
  const doc = await PDFDocument.load(new Uint8Array(await file.arrayBuffer()))
  return doc.getPages().map((page) => page.getSize())
}

const flat = (width: number, height: number) =>
  sharp({ create: { width, height, channels: 3, background: { r: 230, g: 225, b: 215 } } })

describe("a gallery photo over the working target", () => {
  it("is scaled down to the target, never refused, with its shape kept", async () => {
    // 8000 x 6000 is 48 Mpx: past the server's 40 Mpx decode line, so it used to be "too large to process".
    const photo = toBlob(await flat(8000, 6000).jpeg().toBuffer(), "image/jpeg")
    const [page] = await pagesOf(await assemblePagesToPdf([photo], { raster: sharpRaster }))
    const dpi = pyNumber("EXTRACTION_DPI")
    const pixels = ((page.width * dpi) / 72) * ((page.height * dpi) / 72)
    expect(serverPlan(page.width, page.height)).toEqual({ dpi })
    expect(pixels).toBeLessThanOrEqual(CAPTURE_TARGET_PX)
    expect(page.width / page.height).toBeCloseTo(4 / 3, 2)
  })

  it("brings a 12 Mpx phone photo down to the same target the camera uses", async () => {
    const photo = toBlob(await flat(4032, 3024).jpeg().toBuffer(), "image/jpeg")
    const [page] = await pagesOf(await assemblePagesToPdf([photo], { raster: sharpRaster }))
    const dpi = pyNumber("EXTRACTION_DPI")
    expect(((page.width * dpi) / 72) * ((page.height * dpi) / 72)).toBeLessThanOrEqual(CAPTURE_TARGET_PX)
  })
})

describe("a gallery photo in another accepted format", () => {
  it.each([
    ["WebP", "image/webp", () => flat(1200, 800).webp().toBuffer()],
    ["TIFF", "image/tiff", () => flat(1200, 800).tiff().toBuffer()],
  ])("%s becomes a JPEG page instead of throwing", async (_name, type, make) => {
    const [page] = await pagesOf(await assemblePagesToPdf([toBlob(await make(), type)], { raster: sharpRaster }))
    const dpi = pyNumber("EXTRACTION_DPI")
    expect(Math.round((page.width * dpi) / 72)).toBe(1200)
    expect(Math.round((page.height * dpi) / 72)).toBe(800)
  })

  it("is an error the caller can show, not a crash, when the browser cannot decode the format", async () => {
    const bmp = new Blob([new Uint8Array([0x42, 0x4d, 0, 0, 0, 0])], { type: "image/bmp" })
    await expect(assemblePagesToPdf([bmp], { raster: sharpRaster })).rejects.toThrow()
  })
})

describe("a gallery photo stored sideways", () => {
  it("reaches the PDF upright: an EXIF turn of 90 degrees swaps the page's sides", async () => {
    // Stored 60 x 40 with orientation 6 (turn clockwise): upright it is 40 wide and 60 tall.
    const photo = toBlob(await flat(60, 40).jpeg().withMetadata({ orientation: 6 }).toBuffer(), "image/jpeg")
    const [page] = await pagesOf(await assemblePagesToPdf([photo], { raster: sharpRaster }))
    expect(page.height).toBeGreaterThan(page.width)
    expect(page.height / page.width).toBeCloseTo(60 / 40, 2)
  })
})

describe("a long paper of big gallery photos", () => {
  /** A 6 Mpx photo of low-contrast detail: 3.2 MB as the phone stored it. Re-encoded at the third
   * quality step (0.72) it is 1.45 MB, inside the flat 1.5 MB page budget yet, 20 times over, past the
   * upload cap; only at the last step (0.62, 0.95 MB) do 20 of them fit. So it passes only when the
   * budget shrinks with the page count. */
  async function bigPhoto(): Promise<Blob> {
    const [width, height] = [3000, 2000]
    const data = Buffer.alloc(width * height * 3)
    let seed = 12345
    const random = (): number => (seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const base = 140 + 80 * Math.sin(x / 90) * Math.cos(y / 70)
        for (let c = 0; c < 3; c++) data[(y * width + x) * 3 + c] = Math.max(0, Math.min(255, base + (random() - 0.5) * 72))
      }
    }
    return toBlob(await sharp(data, { raw: { width, height, channels: 3 } }).jpeg({ quality: 92 }).toBuffer(), "image/jpeg")
  }

  it("fits the upload limit with 20 pages, where the photos as stored would not", async () => {
    const photo = await bigPhoto()
    expect(photo.size * 20, "the fixture must overshoot the cap, or this proves nothing").toBeGreaterThan(uploadCap)
    const file = await assemblePagesToPdf(Array.from({ length: 20 }, () => photo), { raster: sharpRaster })
    expect(file.size).toBeLessThanOrEqual(uploadCap)
    expect(await pagesOf(file)).toHaveLength(20)
  }, 60_000)
})
