import { useEffect, useRef } from "react"
import type { CapturedPage } from "./captureModel"

const revoke = (url: string): void => URL.revokeObjectURL(url)

/**
 * Free the previews of pages that left the stack: removed, deleted, taken over by a retake, sent, or re-cropped.
 * A url still held by a page in the new stack stays, so a re-crop frees the cut copy it replaces and keeps the photo
 * it is cut from (a photo's first page uses one url for both). The screen going away frees what is left.
 */
export function useReleaseDroppedPages(pages: CapturedPage[], release: (url: string) => void = revoke): void {
  const before = useRef(pages)
  useEffect(() => {
    const kept = new Set(pages.flatMap((p) => [p.url, p.originalUrl]))
    for (const p of before.current) for (const url of new Set([p.url, p.originalUrl])) if (!kept.has(url)) release(url)
    before.current = pages
  }, [pages, release])
}
