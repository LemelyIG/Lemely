/* Scroll-edge fade for the sidebar's scroll region. */

export const SCROLL_FADE_PX = 24

export interface ScrollEdges {
  top: boolean
  bottom: boolean
}

/** Which edges have content scrolled out of view. */
export function scrollEdges(scrollTop: number, clientHeight: number, scrollHeight: number): ScrollEdges {
  return {
    top: scrollTop > 1,
    bottom: scrollHeight - clientHeight - scrollTop > 1,
  }
}

/** A mask-image fading only the edges that hide content; null when none do. */
export function scrollFadeMask({ top, bottom }: ScrollEdges): string | null {
  if (!top && !bottom) return null
  const px = SCROLL_FADE_PX
  const from = top ? `transparent 0, #000 ${px}px` : "#000 0"
  const to = bottom ? `#000 calc(100% - ${px}px), transparent 100%` : "#000 100%"
  return `linear-gradient(to bottom, ${from}, ${to})`
}
