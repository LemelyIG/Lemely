import { describe, expect, it } from "vitest"
import { firstPageThumb, renderPdfThumbs, type PdfOpener } from "@/lib/scan/pdfThumbs"

const file = new File(["%PDF-1.4"], "paper.pdf", { type: "application/pdf" })

function opener(numPages: number, log: string[], failOn: number[] = []): PdfOpener {
  return async () => ({
    source: {
      numPages,
      render: async (n: number) => {
        log.push(`render ${n}`)
        if (failOn.includes(n)) throw new Error("bad page")
        return new Blob([String(n)])
      },
    },
    destroy: () => { log.push("destroy") },
  })
}

describe("renderPdfThumbs", () => {
  it("reports the page count first, then each page in order, then frees the document", async () => {
    const log: string[] = []
    const events: string[] = []
    await renderPdfThumbs(file, { onTotal: (n) => events.push(`total ${n}`), onThumb: (i) => events.push(`thumb ${i}`) }, { signal: new AbortController().signal, open: opener(3, log) })
    expect(events).toEqual(["total 3", "thumb 0", "thumb 1", "thumb 2"])
    expect(log).toEqual(["render 1", "render 2", "render 3", "destroy"])
  })

  it("renders only the first maxPages pages but still reports the full count", async () => {
    const log: string[] = []
    const events: string[] = []
    await renderPdfThumbs(file, { onTotal: (n) => events.push(`total ${n}`), onThumb: (i) => events.push(`thumb ${i}`) }, { signal: new AbortController().signal, open: opener(10, log), maxPages: 2 })
    expect(events).toEqual(["total 10", "thumb 0", "thumb 1"])
  })

  it("stops rendering once aborted and still frees the document", async () => {
    const log: string[] = []
    const ctl = new AbortController()
    await renderPdfThumbs(file, { onTotal: () => undefined, onThumb: (i) => { if (i === 0) ctl.abort() } }, { signal: ctl.signal, open: opener(5, log) })
    expect(log).toEqual(["render 1", "destroy"])
  })

  it("leaves a page that fails to render without a thumbnail and carries on", async () => {
    const events: string[] = []
    await renderPdfThumbs(file, { onTotal: () => undefined, onThumb: (i) => events.push(`thumb ${i}`) }, { signal: new AbortController().signal, open: opener(3, [], [2]) })
    expect(events).toEqual(["thumb 0", "thumb 2"])
  })

  it("rejects, reporting no count, when the file cannot be opened", async () => {
    const events: string[] = []
    const open: PdfOpener = async () => { throw new Error("not a pdf") }
    await expect(renderPdfThumbs(file, { onTotal: (n) => events.push(`total ${n}`), onThumb: () => undefined }, { signal: new AbortController().signal, open })).rejects.toThrow("not a pdf")
    expect(events).toEqual([])
  })

  it("never opens the document when already aborted", async () => {
    const log: string[] = []
    const ctl = new AbortController()
    ctl.abort()
    await renderPdfThumbs(file, { onTotal: () => log.push("total"), onThumb: () => log.push("thumb") }, { signal: ctl.signal, open: opener(2, log) })
    expect(log).toEqual([])
  })
})

describe("firstPageThumb", () => {
  it("draws only the first page of a PDF", async () => {
    const log: string[] = []
    const blob = await firstPageThumb(file, { open: opener(5, log) })
    expect(blob).toBeInstanceOf(Blob)
    expect(log).toEqual(["render 1", "destroy"])
  })
  it("gives an image back as itself, and nothing for other files", async () => {
    const img = new File(["x"], "p.jpg", { type: "image/jpeg" })
    expect(await firstPageThumb(img)).toBe(img)
    expect(await firstPageThumb(new File(["x"], "n.txt", { type: "text/plain" }))).toBeNull()
  })
  it("gives nothing when the PDF cannot be opened", async () => {
    const open: PdfOpener = async () => { throw new Error("not a pdf") }
    expect(await firstPageThumb(file, { open })).toBeNull()
  })
})
