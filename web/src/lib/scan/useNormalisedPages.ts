import { useCallback, useEffect, useRef, useState } from "react"

import { createPageNormaliser } from "./pageNormaliser"

/** Normalises the pages in the background as they are added (picked or shot), and returns the Send
 * step: `assemble(filename)` waits only for pages not finished yet, then writes the PDF. A page that
 * is removed or replaced stops being worked on; leaving the screen cancels the rest. */
export function useNormalisedPages(pages: readonly { url: string }[]): (filename: string) => Promise<File> {
  const [normaliser] = useState(() => createPageNormaliser())
  const urls = pages.map((page) => page.url)
  const urlsRef = useRef(urls)
  urlsRef.current = urls

  useEffect(() => {
    normaliser.sync(urlsRef.current)
    // The urls are the dependency: the list is a new array on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [normaliser, urls.join("\n")])

  useEffect(() => () => normaliser.dispose(), [normaliser])

  return useCallback(
    async (filename: string) => {
      const normal = await normaliser.collect(urlsRef.current)
      const { assembleNormalPages } = await import("@/lib/pdf/assemblePages")
      return assembleNormalPages(normal, { filename })
    },
    [normaliser],
  )
}
