import { SCAN_ACCEPT } from "@/lib/scanAccept"

const ACCEPTED = new Set(SCAN_ACCEPT.split(","))
export const MAX_SCAN_BYTES = 25 * 1024 * 1024

/** Why a picked or dropped file cannot be marked, or null when it can. */
export function skipReason(file: File): string | null {
  if (!ACCEPTED.has(file.type)) return "not a PDF or image"
  if (file.size > MAX_SCAN_BYTES) return "over 25 MB"
  return null
}

export function splitPicked(files: readonly File[]): { usable: File[]; skipped: { name: string; reason: string }[] } {
  const usable: File[] = []
  const skipped: { name: string; reason: string }[] = []
  for (const file of files) {
    const reason = skipReason(file)
    if (reason) skipped.push({ name: file.name, reason })
    else usable.push(file)
  }
  return { usable, skipped }
}
