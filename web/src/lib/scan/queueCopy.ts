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
    ? { title: "Remove this paper?", description: "This removes the saved copy from this device.", cancelLabel: "Keep it" }
    : { title: `Remove these ${count} papers?`, description: "This removes the saved copies from this device.", cancelLabel: "Keep them" }
}

/** The confirm before a sign-out that would delete papers the student has not sent yet. */
export function signOutUnsentCopy(count: number): { title: string; description: string } {
  return {
    title: "Sign out?",
    description:
      count === 1
        ? "You have 1 paper not sent yet. Signing out removes it."
        : `You have ${count} papers not sent yet. Signing out removes them.`,
  }
}

export function savedAgo(createdAt: number, now: number): string {
  if (now - createdAt < 60_000) return "saved just now"
  const minutes = Math.round((now - createdAt) / 60_000)
  if (minutes < 60) return `saved ${minutes} min ago`
  return `saved ${Math.round(minutes / 60)} h ago`
}
