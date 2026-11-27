export function queueBannerText(count: number): string | null {
  if (count <= 0) return null
  return `${count} ${count === 1 ? "paper" : "papers"} waiting to send`
}

export function savedAgo(createdAt: number, now: number): string {
  if (now - createdAt < 60_000) return "saved just now"
  const minutes = Math.round((now - createdAt) / 60_000)
  if (minutes < 60) return `saved ${minutes} min ago`
  return `saved ${Math.round(minutes / 60)} h ago`
}
