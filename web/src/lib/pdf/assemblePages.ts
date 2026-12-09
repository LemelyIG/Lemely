import { PDFDocument } from "pdf-lib"

import { normalisePage, pageByteBudget, type NormalPage, type PageRaster } from "@/lib/scan/normalisePage"

/*
 * Task 8 (B5b) · assemble captured/picked page images into one PDF.
 *
 * Moved out of `ScannerCamera.tsx` (where it started as a camera-only
 * helper) so `CorrectPaper.tsx`'s multi-file picker can reuse the exact
 * same assembly for photos chosen from the file system, not only ones shot
 * through the camera flow — one implementation of "turn N page images into
 * a marking-ready PDF", not two that could drift.
 *
 * Runs in Node under Vitest as well as the browser: `pdf-lib` has no DOM
 * dependency, which is what lets `assemblePages.test.ts` exercise this
 * directly against synthetic PNG/JPEG fixtures (D3.20 — no jsdom here).
 */

export interface AssemblePagesOptions {
  filename?: string
  /** The image decoder pages are normalised with; the browser's when left out, none when null. */
  raster?: PageRaster | null
}

/** The server renders every PDF page at this many dots per inch (`EXTRACTION_DPI` in
 * lemely/io/_scan_common.py; a vitest reads that file and fails if the two drift). */
const SERVER_RENDER_DPI = 200

/** Points on the page per image pixel. A page is judged by the pixels it has at SERVER_RENDER_DPI:
 * at one point per pixel a 12 Mpx photo became a 94 Mpx page, past the server's "too large to
 * process" line, and a 16:9 or 4:3 camera frame was refused for its size. At 72/200 the server
 * renders the page 1:1, so the image's own pixels are what the limits count. */
const POINTS_PER_PIXEL = 72 / SERVER_RENDER_DPI

/** Assembles page images into a single multi-page PDF, one page per image, sized so the server renders
 * it at its own pixel size. Each page first goes through `normalisePage`, the step camera and gallery
 * pages share: upright, within the pixel target and its share of the upload limit, always a JPEG or a
 * small PNG. A page that cannot be read as a picture makes this reject. The scan screens normalise their
 * pages in the background as they are added (`pageNormaliser`) and use `assembleNormalPages`. */
export async function assemblePagesToPdf(
  pages: readonly Blob[],
  options?: AssemblePagesOptions,
): Promise<File> {
  const budget = pageByteBudget(pages.length)
  const normal: NormalPage[] = []
  for (const page of pages) normal.push(await normalisePage(page, { raster: options?.raster, budget }))
  return assembleNormalPages(normal, options)
}

/** Puts pages that are already normalised into one PDF: only embedding and writing, no image work. */
export async function assembleNormalPages(
  pages: readonly NormalPage[],
  options?: Pick<AssemblePagesOptions, "filename">,
): Promise<File> {
  const filename = options?.filename ?? "scan.pdf"
  const pdfDoc = await PDFDocument.create()

  for (const { bytes, format } of pages) {
    const image = format === "png" ? await pdfDoc.embedPng(bytes) : await pdfDoc.embedJpg(bytes)
    const size = image.size()
    const width = size.width * POINTS_PER_PIXEL
    const height = size.height * POINTS_PER_PIXEL
    const pdfPage = pdfDoc.addPage([width, height])
    pdfPage.drawImage(image, { x: 0, y: 0, width, height })
  }

  const pdfBytes = await pdfDoc.save()
  // pdf-lib's Uint8Array is typed over ArrayBufferLike (may include
  // SharedArrayBuffer), which the DOM File/Blob constructors reject at the
  // type level. Copy into a plain ArrayBuffer-backed view first.
  const buffer = new ArrayBuffer(pdfBytes.byteLength)
  new Uint8Array(buffer).set(pdfBytes)
  return new File([buffer], filename, { type: "application/pdf" })
}
