/**
 * Page thumbnails passed from the upload screen to the marking screen, so the board shows the
 * student's own pages the moment it opens. The urls belong to whoever holds them: the upload screen
 * must not free a stashed url, and the marking screen frees what it takes.
 */
const held = new Map<string, (string | null)[]>()

export function stashThumbs(paperId: string, thumbs: (string | null)[]): void {
  held.set(paperId, thumbs)
}

/** The stashed thumbnails, left in place (a render may run twice before the screen settles). */
export function peekThumbs(paperId: string): (string | null)[] {
  return held.get(paperId) ?? []
}

/** The stashed thumbnails, once: a second call (or another paper) gets none. */
export function takeThumbs(paperId: string): (string | null)[] {
  const thumbs = held.get(paperId) ?? []
  held.delete(paperId)
  return thumbs
}

export function isStashed(url: string): boolean {
  for (const thumbs of held.values()) if (thumbs.includes(url)) return true
  return false
}

/** Free a page url unless it is waiting to be handed to the marking screen. */
export function revokeUnlessStashed(url: string): void {
  if (!isStashed(url)) URL.revokeObjectURL(url)
}
