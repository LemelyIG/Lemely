import { getCorpusFileLink } from "@/lib/adminReference"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"

const STORAGE_ORIGIN = "https://storage.googleapis.com"

/** The signed link to a stored file, or null: it may only point at Google Cloud Storage. */
export function corpusLinkTarget(raw: unknown): string | null {
  if (typeof raw !== "string" || !URL.canParse(raw)) return null
  const url = new URL(raw)
  // A blob: address reports the origin it was made in, so the scheme is checked too.
  return url.protocol === "https:" && url.origin === STORAGE_ORIGIN && url.username === "" && url.password === "" ? url.href : null
}

/**
 * Opens a stored file in a new tab: a five-minute link, asked for on the press
 * and never kept. Resolves to what to tell the admin, or null.
 */
export async function openCorpusFile(sha256: string, signal: AbortSignal): Promise<string | null> {
  // Opened in the press itself, or the browser blocks it.
  const tab = window.open("about:blank", "_blank")
  if (tab === null) return "Your browser blocked the new tab."
  // The file's page must not reach back into the console.
  tab.opener = null
  try {
    const { url } = await getCorpusFileLink(sha256, { signal })
    const target = corpusLinkTarget(url)
    if (signal.aborted || target === null) {
      tab.close()
      return signal.aborted ? null : "This file can't be opened here."
    }
    tab.location.replace(target)
    return null
  } catch (error) {
    tab.close()
    return signal.aborted ? null : adminLoadFailureMessage(error)
  }
}
