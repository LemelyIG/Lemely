import { useEffect, useRef, useState } from "react"
import { peekThumbs, takeThumbs } from "./thumbHandoff"

/**
 * The thumbnails the upload screen handed over for this paper. They are freed when this screen goes
 * away. The free waits a tick so a development double-mount (unmount, then mount) keeps them.
 */
export function useHandedThumbs(paperId: string): (string | null)[] {
  const [thumbs] = useState(() => peekThumbs(paperId))
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      setTimeout(() => {
        if (mounted.current) return
        takeThumbs(paperId)
        thumbs.forEach((url) => { if (url) URL.revokeObjectURL(url) })
      }, 0)
    }
  }, [paperId, thumbs])
  return thumbs
}
