import { readFileSync } from "node:fs"
import { join } from "node:path"
import { PDFDocument } from "pdf-lib"
import { describe, expect, it } from "vitest"

import { assemblePagesToPdf } from "@/lib/pdf/assemblePages"

/*
 * Minimal, genuinely valid 4x4 fixtures (generated once via Pillow, base64
 * pinned here) rather than hand-rolled byte arrays — `pdf-lib`'s
 * `embedPng`/`embedJpg` parse real PNG/JPEG structure, and a fake header
 * would only prove this test can fool the decoder, not that the assembly
 * works against images a camera or a file picker would actually produce.
 */
const PNG_BASE64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAFElEQVR4nGM8YWTEAANMDEgANwcAPDIBNLzWzv0AAAAASUVORK5CYII="
const JPEG_BASE64 =
  "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAAEAAQDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDyeiiivzw/sg//2Q=="

function base64ToBlob(base64: string, type: string): Blob {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))
  return new Blob([bytes], { type })
}

describe("assemblePagesToPdf", () => {
  it("assembles a PNG and a JPEG page into one two-page PDF", async () => {
    const png = base64ToBlob(PNG_BASE64, "image/png")
    const jpeg = base64ToBlob(JPEG_BASE64, "image/jpeg")

    const file = await assemblePagesToPdf([png, jpeg])

    expect(file.type).toBe("application/pdf")
    expect(file.name).toBe("scan.pdf")

    const bytes = new Uint8Array(await file.arrayBuffer())
    const doc = await PDFDocument.load(bytes)
    expect(doc.getPageCount()).toBe(2)
  })

  it("honours a custom filename", async () => {
    const png = base64ToBlob(PNG_BASE64, "image/png")
    const file = await assemblePagesToPdf([png], { filename: "correction.pdf" })
    expect(file.name).toBe("correction.pdf")
  })

  it("assembles a single page", async () => {
    const jpeg = base64ToBlob(JPEG_BASE64, "image/jpeg")
    const file = await assemblePagesToPdf([jpeg])
    const bytes = new Uint8Array(await file.arrayBuffer())
    const doc = await PDFDocument.load(bytes)
    expect(doc.getPageCount()).toBe(1)
  })
})

/*
 * The size of a PDF page is what the server judges a scan by: `plan_page_dpi` renders every page at
 * EXTRACTION_DPI, so a page that is W x H points becomes W*H*(dpi/72)^2 pixels, and a page past
 * MAX_DECODE_PX is refused ("too large to process") while one past MAX_PAGE_PX is scaled down.
 * Pages used to be written at 1 point per pixel, so a 12 Mpx camera frame meant 94 Mpx and a
 * refusal. A page is now written at 72/EXTRACTION_DPI points per pixel, so the server renders it
 * 1:1 and the only limit that applies is the pixel cap the capture is already held to.
 */
const py = readFileSync(join(import.meta.dirname, "..", "..", "..", "lemely", "io", "_scan_common.py"), "utf8")
const pyNumber = (name: string): number => {
  const found = new RegExp(`^${name}(?::[^=]+)? *= *([0-9_.]+)`, "m").exec(py)
  if (!found) throw new Error(`${name} not found in _scan_common.py`)
  return Number(found[1].replaceAll("_", ""))
}

/** The one marker block pdf-lib reads a JPEG's size from: a frame header, no pixels. */
function jpegOfSize(width: number, height: number): Blob {
  const u16 = (n: number): number[] => [n >> 8, n & 0xff]
  const bytes = [0xff, 0xd8, 0xff, 0xc0, 0x00, 0x11, 0x08, ...u16(height), ...u16(width), 0x03, 1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0, 0xff, 0xd9]
  return new Blob([new Uint8Array(bytes)], { type: "image/jpeg" })
}

/** `plan_page_dpi` of lemely/io/_scan_common.py, written out. */
function serverPlan(widthPt: number, heightPt: number): { dpi: number } | "refused" {
  const dpi = pyNumber("EXTRACTION_DPI")
  const px = widthPt * heightPt * (dpi / 72) ** 2
  if (px <= pyNumber("MAX_PAGE_PX")) return { dpi }
  if (px <= pyNumber("MAX_DECODE_PX")) return { dpi: Math.floor(dpi * Math.sqrt(pyNumber("MAX_PAGE_PX") / px)) }
  return "refused"
}

describe("assemblePagesToPdf page size", () => {
  it.each([
    ["4:3 12 Mpx", 4032, 3024],
    ["3:4 12 Mpx", 3024, 4032],
    ["16:9 4K", 3840, 2160],
    ["9:16 4K", 2160, 3840],
    ["16:9 1080p", 1920, 1080],
    ["a 640x480 frame", 640, 480],
    ["4:3 16 Mpx", 4608, 3456],
  ])("writes %s so the server renders it at full DPI, never refused or scaled down", async (_name, w, h) => {
    const file = await assemblePagesToPdf([jpegOfSize(w, h)])
    const doc = await PDFDocument.load(new Uint8Array(await file.arrayBuffer()))
    const { width, height } = doc.getPage(0).getSize()
    expect(serverPlan(width, height)).toEqual({ dpi: pyNumber("EXTRACTION_DPI") })
  })

  it("writes one point per 72/EXTRACTION_DPI pixel, so rendering at EXTRACTION_DPI gives back the image's own pixels", async () => {
    const file = await assemblePagesToPdf([jpegOfSize(4032, 3024)])
    const doc = await PDFDocument.load(new Uint8Array(await file.arrayBuffer()))
    const { width, height } = doc.getPage(0).getSize()
    const dpi = pyNumber("EXTRACTION_DPI")
    expect(Math.round((width * dpi) / 72)).toBe(4032)
    expect(Math.round((height * dpi) / 72)).toBe(3024)
  })

  it("keeps the image's shape on the page, whatever it is", async () => {
    const file = await assemblePagesToPdf([jpegOfSize(3840, 2160), jpegOfSize(2160, 3840)])
    const doc = await PDFDocument.load(new Uint8Array(await file.arrayBuffer()))
    const [a, b] = [doc.getPage(0).getSize(), doc.getPage(1).getSize()]
    expect(a.width / a.height).toBeCloseTo(16 / 9, 3)
    expect(b.width / b.height).toBeCloseTo(9 / 16, 3)
  })

  it("checks itself: a page of 1 point per pixel at 12 Mpx, as these used to be written, is one the server refuses", () => {
    expect(serverPlan(4032, 3024)).toBe("refused")
  })
})

/*
 * The sizes a phone camera or a gallery photo actually has. Before the page sizing change each of
 * these became a PDF page the server refused ("too large to process"): they are pinned here at the
 * point where a page is judged, as the pages of one assembled PDF, rendered the way the server
 * renders them. There is no image decoder under Node, so these pages are embedded as they are, which
 * pins the page sizing alone; in the browser every page first goes through normalisePage, whose
 * scaling, format conversion, EXIF turn and byte budget assemblePagesGallery.test.ts covers.
 */
describe("assemblePagesToPdf with phone and gallery photo sizes", () => {
  const photos: Array<[number, number]> = [
    [4032, 3024],
    [3024, 4032],
    [4608, 3456],
    [3456, 4608],
  ]

  it("assembles 4032x3024 and 4608x3456 photos into pages the server plans under MAX_PAGE_PX, none refused", async () => {
    const file = await assemblePagesToPdf(photos.map(([w, h]) => jpegOfSize(w, h)))
    const doc = await PDFDocument.load(new Uint8Array(await file.arrayBuffer()))
    expect(doc.getPageCount()).toBe(photos.length)
    const dpi = pyNumber("EXTRACTION_DPI")
    for (const [index, page] of doc.getPages().entries()) {
      const { width, height } = page.getSize()
      const rendered = width * height * (dpi / 72) ** 2
      expect(rendered, `page ${index + 1} renders at ${rendered} px`).toBeLessThanOrEqual(pyNumber("MAX_PAGE_PX"))
      expect(serverPlan(width, height), `page ${index + 1} is not refused or scaled`).toEqual({ dpi })
    }
  })

  it("keeps a whole 10-page paper of 16 Mpx photos inside the server's whole-scan pixel budget", async () => {
    const file = await assemblePagesToPdf(Array.from({ length: 10 }, () => jpegOfSize(4608, 3456)))
    const doc = await PDFDocument.load(new Uint8Array(await file.arrayBuffer()))
    const dpi = pyNumber("EXTRACTION_DPI")
    const total = doc.getPages().reduce((sum, page) => {
      const { width, height } = page.getSize()
      return sum + width * height * (dpi / 72) ** 2
    }, 0)
    expect(total).toBeLessThanOrEqual(pyNumber("MAX_SCAN_TOTAL_PX"))
  })
})
