export function queueBannerText(count: number): string | null {
  if (count <= 0) return null
  return `${count} ${count === 1 ? "paper" : "papers"} waiting to send`
}

/** A paper that stopped retrying on its own (see `isFailedUpload`). Said plainly; the two buttons are the next step. */
export function queueFailedText(count: number): string | null {
  if (count <= 0) return null
  return `${count} ${count === 1 ? "paper" : "papers"} couldn't send`
}

/** The confirm before Remove: it deletes the only copy of something the student scanned. */
export function removeFailedCopy(count: number): { title: string; description: string; cancelLabel: string } {
  return count === 1
    ? { title: "Remove this paper?", description: "It was never sent, so it is only saved on this device.", cancelLabel: "Keep it" }
    : { title: `Remove these ${count} papers?`, description: "They were never sent, so they are only saved on this device.", cancelLabel: "Keep them" }
}

export function savedAgo(createdAt: number, now: number): string {
  if (now - createdAt < 60_000) return "saved just now"
  const minutes = Math.round((now - createdAt) / 60_000)
  if (minutes < 60) return `saved ${minutes} min ago`
  return `saved ${Math.round(minutes / 60)} h ago`
}
