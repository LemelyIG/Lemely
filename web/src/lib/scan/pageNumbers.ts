import { useEffect, useRef, type Dispatch } from "react"
import type { CaptureAction, CaptureState } from "./captureModel"

/*
 * Reading the number printed on each page, so the order step can put the pages in order by themselves.
 *
 * The reader is a seam: it takes the pages that have not been read and answers, for each page id, the printed
 * number or null when it cannot be made out. With no reader installed nothing is sorted and no page is marked
 * unclear: the order step is then a plain list the student reorders by hand (drag, or Move earlier and later).
 */

export type PageNumberReader = (pages: readonly { id: string; url: string }[]) => Promise<Record<string, number | null>>

let installed: PageNumberReader | null = null

/** Install the reader the order step uses, or null to remove it. */
export function installPageNumberReader(reader: PageNumberReader | null): void {
  installed = reader
}

/** Whether pages are sorted by themselves: the words on the order step only promise a sort when this is true. */
export function pageNumberReaderInstalled(): boolean {
  return installed !== null
}

/**
 * Read the pages that have no number yet and sort them, once per added batch. A sort the student undoes
 * stays undone: only pages that were never read start another read.
 */
export function useAutoOrder(capture: CaptureState, dispatch: Dispatch<CaptureAction>, active: boolean): void {
  // Pages already read, or being read: a page is asked about once.
  const tried = useRef(new Set<string>())
  useEffect(() => {
    const read = installed
    if (!active || !read) return
    const unread = capture.pages.filter((p) => p.printed === undefined && !tried.current.has(p.id))
    if (unread.length === 0) return
    unread.forEach((p) => tried.current.add(p.id))
    read(unread.map((p) => ({ id: p.id, url: p.url })))
      .then((numbers) => {
        // A page removed meanwhile is simply not in the list any more: the numbers only land on pages that are.
        dispatch({ type: "numbers", read: numbers })
        dispatch({ type: "sort" })
      })
      .catch(() => {
        // An unreadable batch is not an error the student can act on: the list stays in the order scanned.
        unread.forEach((p) => tried.current.delete(p.id))
      })
  }, [active, capture.pages, dispatch])
}
