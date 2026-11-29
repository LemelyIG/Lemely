/** Page thumbnails of a PDF, drawn in the browser the moment a file is picked. */

/** Wide enough for a tile on a 2x phone screen; small enough to draw in a few milliseconds. */
export const THUMB_WIDTH_PX = 240
/** Past this many pages, tiles stay numbered without a picture. */
export const MAX_THUMB_PAGES = 30

export interface PdfPageSource {
  numPages: number
  /** The thumbnail of page `pageNumber` (1-based), or null when nothing could be drawn. */
  render: (pageNumber: number, width: number) => Promise<Blob | null>
}

export type PdfOpener = (file: File) => Promise<{ source: PdfPageSource; destroy: () => void }>

/** Opens the PDF with pdf.js. The library and its worker load only when a PDF is picked. */
export const openPdfJs: PdfOpener = async (file) => {
  const pdfjs = await import("pdfjs-dist")
  pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).href
  const doc = await pdfjs.getDocument({ data: new Uint8Array(await file.arrayBuffer()) }).promise
  return {
    source: {
      numPages: doc.numPages,
      render: async (pageNumber, width) => {
        const page = await doc.getPage(pageNumber)
        const natural = page.getViewport({ scale: 1 })
        const viewport = page.getViewport({ scale: width / natural.width })
        const canvas = document.createElement("canvas")
        canvas.width = Math.ceil(viewport.width)
        canvas.height = Math.ceil(viewport.height)
        const ctx = canvas.getContext("2d")
        if (!ctx) return null
        await page.render({ canvas, canvasContext: ctx, viewport }).promise
        page.cleanup()
        return new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.8))
      },
    },
    destroy: () => void doc.destroy(),
  }
}

/**
 * Reports the page count as soon as the PDF opens, then each page's thumbnail in order. A page that
 * fails to draw is skipped (its tile keeps its number). Rejects when the file cannot be opened.
 */
export async function renderPdfThumbs(
  file: File,
  on: { onTotal: (pages: number) => void; onThumb: (index: number, blob: Blob) => void },
  opts: { signal: AbortSignal; open?: PdfOpener; maxPages?: number },
): Promise<void> {
  if (opts.signal.aborted) return
  const { source, destroy } = await (opts.open ?? openPdfJs)(file)
  try {
    if (opts.signal.aborted) return
    on.onTotal(source.numPages)
    const last = Math.min(source.numPages, opts.maxPages ?? MAX_THUMB_PAGES)
    for (let n = 1; n <= last; n += 1) {
      if (opts.signal.aborted) return
      const blob = await source.render(n, THUMB_WIDTH_PX).catch(() => null)
      if (blob && !opts.signal.aborted) on.onThumb(n - 1, blob)
    }
  } finally {
    destroy()
  }
}
