import { useEffect, useState } from "react"
import { renderPdfThumbs, MAX_THUMB_PAGES } from "./pdfThumbs"
import { revokeUnlessStashed } from "./thumbHandoff"

export interface PdfThumbs {
  /** The PDF's page count once it has opened, else null. */
  total: number | null
  /** One entry per page up to the cap, null until that page is drawn. */
  thumbs: (string | null)[]
}

const NONE: PdfThumbs = { total: null, thumbs: [] }

/** Draws a picked PDF's page thumbnails in the browser, in order, as fast as they render. */
export function usePdfThumbs(file: File | null): PdfThumbs {
  const [state, setState] = useState<PdfThumbs>(NONE)
  useEffect(() => {
    setState(NONE)
    if (!file || file.type !== "application/pdf") return
    const ctl = new AbortController()
    const urls: string[] = []
    renderPdfThumbs(
      file,
      {
        onTotal: (total) => setState({ total, thumbs: Array.from({ length: Math.min(total, MAX_THUMB_PAGES) }, () => null) }),
        onThumb: (index, blob) => {
          const url = URL.createObjectURL(blob)
          urls.push(url)
          setState((s) => ({ ...s, thumbs: s.thumbs.map((u, i) => (i === index ? url : u)) }))
        },
      },
      { signal: ctl.signal },
    ).catch(() => undefined)
    return () => {
      ctl.abort()
      urls.forEach(revokeUnlessStashed)
    }
  }, [file])
  return state
}
