import { ApiError } from "@/lib/api"
import { referenceErrorCode, type DatasetId } from "@/lib/adminReference"
import { releaseRefusal, type BlockedReason } from "@/lib/adminRelease"
import { DATASET_LABEL } from "../screens/reference/referenceModel"
import type { CancelReason, ConfirmOp } from "./confirmMachine"

/* Every word the confirmation shows, per operation (plan Task 11, copy exact). */

export interface Counts {
  added: number
  changed: number
  removed: number
}

export type { BlockedReason }

export interface BlockedRow {
  dataset: DatasetId
  key: string
  reason: BlockedReason
  /** The later release's label, "R-0005". */
  byRelease: string | null
  /** For `in_use`: what still uses the row, in the server's admin words. */
  message?: string | null
}

export type ConfirmSubject =
  | {
      op: "release"
      releaseNo: string
      counts: Partial<Record<DatasetId, Counts>>
      students: number
      /** Rows changed only in production that this release replaces. */
      drift: number
      /** Teacher-uploaded rows this release leaves alone. */
      kept: number
    }
  | {
      op: "rollback" | "restore"
      releaseNo: string
      undoable: number
      blocked: BlockedRow[]
      /** Undo the other rows and keep the blocked ones. */
      partial: boolean
    }

export type LineIcon = "data" | "students" | "marked" | "undo" | "drift" | "kept"

export interface ConfirmCopy {
  op: ConfirmOp
  title: string
  lines: { icon: LineIcon; text: string }[]
  /** A partial rollback's rows that stay, with why. */
  blocked: string[]
  action: string
  windowText(seconds: number): string
  nowText: string
  /** The window while the leave question is open. */
  heldText: string
  doneText: string
  unknownText: string
  cancelledText(reason: CancelReason): string
  failedText(error: unknown): string
  /** Under the fresh sign-in a resend waits on: why it is asked, and what comes next. */
  againText: string
  /** Asked before the page is left in the window or while sending: what leaving does. */
  leave: Record<"window" | "sending", LeaveQuestion>
}

export interface LeaveQuestion {
  title: string
  body: string
  leave: string
}

function leaveCopy(op: ConfirmOp, no: string): ConfirmCopy["leave"] {
  return {
    window: {
      title: `Leave and cancel the ${op === "release" ? "release" : op === "rollback" ? "rollback" : "restore"}?`,
      body: `${no} has not been sent yet. Leaving this page cancels it, and nothing changes in production.`,
      leave: "Leave and cancel",
    },
    sending: {
      title: "Production is still answering",
      body: `${no} has been sent. If you leave now you may not see production’s answer. Check the history on Releases to see whether it landed.`,
      leave: "Leave anyway",
    },
  }
}


const n = (value: number) => value.toLocaleString("en-GB")
const rows = (count: number) => (count === 1 ? "1 row" : `${n(count)} rows`)

const BLOCKED: Record<BlockedReason, (by: string | null) => string> = {
  teacher: () => "uploaded by a teacher",
  changed: (by) => (by ? `changed again by ${by}` : "changed again since"),
  in_use: () => "still in use",
  object_missing: () => "its file is no longer stored",
}

/** Why a row stays: the server's own words for what uses it, else the reason's. */
export function blockedWhy(row: Pick<BlockedRow, "reason" | "byRelease" | "message">): string {
  return row.reason === "in_use" && row.message ? lowerFirst(row.message.replace(/\.$/, "")) : BLOCKED[row.reason](row.byRelease)
}

const lowerFirst = (text: string) => text.charAt(0).toLowerCase() + text.slice(1)

const NOT: Record<ConfirmOp, string> = { release: "Not released", rollback: "Not rolled back", restore: "Not restored" }

const CANCELLED: Record<CancelReason, string> = {
  user: "",
  left: "",
  background: ": the page was in the background.",
  env: ": the environment changed.",
  session: ": the signed-in account changed.",
  elevation: ": the elevated session ended.",
  changed: ": the preview changed.",
}

const REFUSED: Record<string, string> = {
  elevation_required: "production asked for a fresh sign-in again.",
  not_landed: "production has no record of it.",
  preview_stale: "the preview is out of date. Open it again.",
  drift_unaccepted: "the preview changed. Open it again.",
  removals_unaccepted: "the preview changed. Open it again.",
  transfer_closed: "the transfer was closed.",
  transfer_incomplete: "the transfer is not complete.",
  rollback_blocked: "some rows changed since the preview. Open it again.",
}

export function confirmCopy(subject: ConfirmSubject): ConfirmCopy {
  const no = subject.releaseNo
  const not = NOT[subject.op]
  const shared = {
    op: subject.op,
    cancelledText: (reason: CancelReason) => `${not}${CANCELLED[reason] || "."}`,
    failedText(error: unknown) {
      const code = typeof error === "string" ? error : error instanceof ApiError ? referenceErrorCode(error) : null
      const plain = releaseRefusal(code)
      const said = plain ? plain.charAt(0).toLowerCase() + plain.slice(1) : (code && REFUSED[code]) || "production refused it."
      return `${not}: ${said}`
    },
  }

  if (subject.op === "release") {
    const lines: ConfirmCopy["lines"] = Object.entries(subject.counts).map(([dataset, c]) => ({
      icon: "data",
      text: `${DATASET_LABEL[dataset as DatasetId]} +${n(c.added)} added, ${n(c.changed)} changed, ${n(c.removed)} removed.`,
    }))
    lines.push({
      icon: "students",
      text:
        subject.students === 1
          ? "About 1 student takes these subjects. They see the new data on their next page load."
          : `About ${n(subject.students)} students take these subjects. They see the new data on their next page load.`,
    })
    if (subject.drift > 0) {
      lines.push({ icon: "drift", text: `${rows(subject.drift)} changed only in production ${subject.drift === 1 ? "is" : "are"} replaced.` })
    }
    if (subject.kept > 0) {
      lines.push({ icon: "kept", text: `${rows(subject.kept)} uploaded by teachers ${subject.kept === 1 ? "stays as it is" : "stay as they are"}.` })
    }
    lines.push({ icon: "marked", text: "Papers already marked keep the grade they were given." })
    lines.push({ icon: "undo", text: "You can roll this release back from Releases." })
    return {
      ...shared,
      title: `Release ${no} to production?`,
      lines,
      blocked: [],
      action: "Release to production",
      windowText: (s) => `Releasing ${no} to production in ${s}s`,
      nowText: `Releasing ${no} to production now.`,
      heldText: `Release of ${no} paused. Nothing has been sent.`,
      doneText: `${no} is live in production.`,
      unknownText: `Production did not answer. ${no} may have been released.`,
      againText: `Production asked you to sign in again, so ${no} was not released. Next: you’ll read and confirm Release ${no} again.`,
      leave: leaveCopy("release", no),
    }
  }

  const rollback = subject.op === "rollback"
  const partial = subject.partial && subject.blocked.length > 0
  return {
    ...shared,
    title: rollback ? `Roll back ${no} in production?` : `Restore ${no} in production?`,
    lines: [
      {
        icon: "data",
        text: rollback
          ? `${rows(subject.undoable)} ${subject.undoable === 1 ? "goes back to how it was" : "go back to how they were"} before ${no}.`
          : `${rows(subject.undoable)} ${subject.undoable === 1 ? "goes" : "go"} back to how ${no} left ${subject.undoable === 1 ? "it" : "them"}.`,
      },
      ...(partial ? [{ icon: "kept" as const, text: `${rows(subject.blocked.length)} ${subject.blocked.length === 1 ? "stays as it is" : "stay as they are"}:` }] : []),
      { icon: "marked", text: "Papers already marked keep the grade they were given." },
      { icon: "undo", text: rollback ? "You can restore it from Releases." : "You can roll it back from Releases." },
    ],
    blocked: partial
      ? subject.blocked.map((row) => `${DATASET_LABEL[row.dataset]} ${row.key}: ${blockedWhy(row)}`)
      : [],
    action: partial
      ? subject.undoable === 1
        ? `${rollback ? "Undo" : "Restore"} the other row`
        : `${rollback ? "Undo" : "Restore"} the other ${n(subject.undoable)} rows`
      : rollback
        ? `Roll back ${no}`
        : `Restore ${no}`,
    windowText: (s) => (rollback ? `Rolling back ${no} in production in ${s}s` : `Restoring ${no} in production in ${s}s`),
    nowText: rollback ? `Rolling back ${no} in production now.` : `Restoring ${no} in production now.`,
    heldText: `${rollback ? "Rollback" : "Restore"} of ${no} paused. Nothing has been sent.`,
    doneText: rollback ? `${no} is rolled back in production.` : `${no} is restored in production.`,
    unknownText: rollback ? `Production did not answer. ${no} may have been rolled back.` : `Production did not answer. ${no} may have been restored.`,
    againText: rollback
      ? `Production asked you to sign in again, so ${no} was not rolled back. Next: you’ll read and confirm the rollback of ${no} again.`
      : `Production asked you to sign in again, so ${no} was not restored. Next: you’ll read and confirm the restore of ${no} again.`,
    leave: leaveCopy(subject.op, no),
  }
}
