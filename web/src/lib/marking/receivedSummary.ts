/** The part of a sent file the summary reads. */
export interface SummaryFile {
  state: "sending" | "sent" | "failed"
  skipped: string | null
}

export interface ReceivedSummary {
  /** Files that finished sending. A skipped or failed file never counts. */
  received: number
  /** Files still going up. */
  sending: number
  /** Nothing is left to send. */
  done: boolean
  headline: string
  /** `sending` while files are going up, `done` once at least one arrived and none are left, else `none`. */
  tone: "sending" | "done" | "none"
}

const files = (n: number): string => (n === 1 ? "file" : "files")

/** The headline over a list of sent files: it only says "received" for files that really arrived. */
export function receivedSummary(list: readonly SummaryFile[]): ReceivedSummary {
  const counted = list.filter((f) => !f.skipped)
  const received = counted.filter((f) => f.state === "sent").length
  const sending = counted.filter((f) => f.state === "sending").length
  const done = sending === 0
  if (!done) {
    return {
      received,
      sending,
      done,
      tone: "sending",
      headline: received === 0 ? `Sending ${sending} ${files(sending)}` : `${received} of ${received + sending} files received`,
    }
  }
  if (received > 0) return { received, sending, done, tone: "done", headline: `${received} ${files(received)} received` }
  return { received, sending, done, tone: "none", headline: "No files sent" }
}
