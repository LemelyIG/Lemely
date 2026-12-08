import sharp from "sharp"
import { describe, expect, it, vi } from "vitest"

import { PAGE_BYTE_BUDGET } from "@/lib/scan/captureFrame"
import { SCAN_BYTE_BUDGET, normalisePage, pageByteBudget, type PageRaster } from "@/lib/scan/normalisePage"

import { sharpRaster, toBlob } from "./sharpRaster"

/*
 * The shared step between a page image and the PDF. The decisive rule is the first one: a page that
 * is already upright, within the pixel target and within budget (every camera page) is passed through
 * byte for byte, so it is never compressed twice and the decoder is not even asked.
 */
const flat = (width: number, height: number) =>
  sharp({ create: { width, height, channels: 3, background: { r: 230, g: 225, b: 215 } } })

const spyRaster = (): { raster: PageRaster; decode: ReturnType<typeof vi.fn> } => {
  const decode = vi.fn(sharpRaster.decode)
  return { raster: { decode }, decode }
}

describe("normalisePage", () => {
  it("passes an upright JPEG within target and budget through untouched, without decoding it", async () => {
    const jpeg = await flat(1200, 800).jpeg().toBuffer()
    const { raster, decode } = spyRaster()
    const page = await normalisePage(toBlob(jpeg, "image/jpeg"), { raster })
    expect(Buffer.from(page.bytes).equals(jpeg)).toBe(true)
    expect(page.format).toBe("jpeg")
    expect(decode).not.toHaveBeenCalled()
  })

  it("passes a small PNG through as a PNG", async () => {
    const png = await flat(300, 200).png().toBuffer()
    const { raster, decode } = spyRaster()
    const page = await normalisePage(toBlob(png, "image/png"), { raster })
    expect(page.format).toBe("png")
    expect(Buffer.from(page.bytes).equals(png)).toBe(true)
    expect(decode).not.toHaveBeenCalled()
  })

  it("re-renders a JPEG carrying any EXIF turn, a half turn included (whose sides do not change)", async () => {
    for (const orientation of [2, 3, 6, 8]) {
      const jpeg = await flat(60, 40).jpeg().withMetadata({ orientation }).toBuffer()
      const page = await normalisePage(toBlob(jpeg, "image/jpeg"), { raster: sharpRaster })
      const meta = await sharp(Buffer.from(page.bytes)).metadata()
      expect(page.format, `orientation ${orientation}`).toBe("jpeg")
      expect(meta.orientation ?? 1, `orientation ${orientation} baked in`).toBe(1)
      expect([meta.width, meta.height], `orientation ${orientation}`).toEqual(orientation >= 5 ? [40, 60] : [60, 40])
    }
  })

  it("reads an EXIF turn written in either byte order as a turn, and orientation 1 as upright", async () => {
    // sharp writes little-endian EXIF; a big-endian one is made by hand below from the same APP1.
    const little = await flat(60, 40).jpeg().withMetadata({ orientation: 6 }).toBuffer()
    const app1 = little.indexOf(Buffer.from([0xff, 0xe1]))
    const tiff = app1 + 4 + 6
    const big = Buffer.from(little)
    expect(little.subarray(tiff, tiff + 2).toString("latin1")).toBe("II")
    big.write("MM", tiff, "latin1")
    big.writeUInt16BE(42, tiff + 2)
    big.writeUInt32BE(little.readUInt32LE(tiff + 4), tiff + 4)
    const count = little.readUInt16LE(tiff + 8)
    big.writeUInt16BE(count, tiff + 8)
    for (let n = 0; n < count; n++) {
      const entry = tiff + 10 + n * 12
      big.writeUInt16BE(little.readUInt16LE(entry), entry)
      big.writeUInt16BE(little.readUInt16LE(entry + 2), entry + 2)
      big.writeUInt32BE(little.readUInt32LE(entry + 4), entry + 4)
      big.writeUInt16BE(little.readUInt16LE(entry + 8), entry + 8)
    }
    const { raster, decode } = spyRaster()
    const page = await normalisePage(toBlob(big, "image/jpeg"), { raster })
    expect(decode).toHaveBeenCalledOnce()
    expect((await sharp(Buffer.from(page.bytes)).metadata()).height).toBe(60)

    const upright = await flat(60, 40).jpeg().withMetadata({ orientation: 1 }).toBuffer()
    const untouched = spyRaster()
    await normalisePage(toBlob(upright, "image/jpeg"), { raster: untouched.raster })
    expect(untouched.decode).not.toHaveBeenCalled()
  })

  it("re-encodes an over-budget JPEG at falling quality, and a heavy PNG as a JPEG", async () => {
    const wide = await flat(2000, 1500).png().toBuffer()
    const pngPage = await normalisePage(toBlob(wide, "image/png"), { raster: sharpRaster, budget: 1000 })
    expect(pngPage.format).toBe("jpeg")
    const jpeg = await flat(2000, 1500).jpeg({ quality: 100 }).toBuffer()
    const jpegPage = await normalisePage(toBlob(jpeg, "image/jpeg"), { raster: sharpRaster, budget: 1000 })
    expect(jpegPage.bytes.byteLength).toBeLessThan(jpeg.byteLength)
  })

  it("keeps the original when it is upright and already smaller than any re-encode could make it", async () => {
    const jpeg = await flat(64, 64).jpeg({ quality: 1 }).toBuffer()
    const page = await normalisePage(toBlob(jpeg, "image/jpeg"), { raster: sharpRaster, budget: 1 })
    expect(Buffer.from(page.bytes).equals(jpeg)).toBe(true)
  })

  it("without a decoder lets a JPEG or PNG through as it is, and refuses any other format", async () => {
    const big = await flat(4032, 3024).jpeg().toBuffer()
    expect((await normalisePage(toBlob(big, "image/jpeg"), { raster: null })).format).toBe("jpeg")
    const webp = await flat(100, 100).webp().toBuffer()
    await expect(normalisePage(toBlob(webp, "image/webp"), { raster: null })).rejects.toThrow()
  })

  it("rejects bytes the decoder cannot read", async () => {
    await expect(normalisePage(new Blob([new Uint8Array(40)], { type: "image/jpeg" }), { raster: sharpRaster })).rejects.toThrow()
  })

  it("does not call the browser's decoder in Node, where there is none, for an ordinary JPEG", async () => {
    const jpeg = await flat(300, 200).jpeg().toBuffer()
    expect((await normalisePage(toBlob(jpeg, "image/jpeg"))).format).toBe("jpeg")
  })
})

describe("pageByteBudget", () => {
  it("is the per-page budget while the whole scan fits the budget with room to spare", () => {
    expect(pageByteBudget(1)).toBe(PAGE_BYTE_BUDGET)
    expect(pageByteBudget(16)).toBe(PAGE_BYTE_BUDGET)
  })

  it("shrinks with the page count so that every page at its budget together stays within the scan budget", () => {
    for (const pages of [17, 20, 30, 60]) {
      expect(pageByteBudget(pages) * pages).toBeLessThanOrEqual(SCAN_BYTE_BUDGET)
      expect(pageByteBudget(pages)).toBeLessThan(PAGE_BYTE_BUDGET)
    }
  })

  it("is the per-page budget for no pages", () => {
    expect(pageByteBudget(0)).toBe(PAGE_BYTE_BUDGET)
  })
})
