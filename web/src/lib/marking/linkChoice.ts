import type { Batch, PaperLink, RecentUploadList, StudentOption, StudentOptions } from "@/lib/markingTypes"
import { isLinked, needsName, type LinkProblem } from "./viewModel"

/** What the "Marked as" line shows the moment a student is chosen, before the server answers. */
export function optimisticLink(option: StudentOption | null): PaperLink {
  if (!option) return { state: "declined", student: null }
  return { state: "confirmed", student: { studentId: option.studentId, displayName: option.displayName } }
}

/** Which problem a failed save is: 403 the student left, 409 another paper has them, anything else a plain failure. */
export function choiceProblem(error: unknown, name: string | null): LinkProblem {
  const status = (error as { status?: number } | null)?.status
  if (status === 403) return { kind: "left_class" }
  if (status === 409) return { kind: "taken", name: name ?? "that student" }
  return { kind: "save_failed" }
}

export type ChoiceResult = { ok: true; options: StudentOptions } | { ok: false; problem: LinkProblem }

/**
 * Save a student choice optimistically: show it now, send it, and put things back with the right
 * words if the server says no. `snapshot` and `restore` are the caller's way to undo what `apply` did.
 */
export async function chooseStudent<S>(args: {
  option: StudentOption | null
  snapshot: () => S
  apply: (link: PaperLink) => void
  restore: (snapshot: S) => void
  put: (studentId: string | null) => Promise<StudentOptions>
}): Promise<ChoiceResult> {
  const before = args.snapshot()
  args.apply(optimisticLink(args.option))
  try {
    return { ok: true, options: await args.put(args.option?.studentId ?? null) }
  } catch (error) {
    args.restore(before)
    return { ok: false, problem: choiceProblem(error, args.option?.displayName ?? null) }
  }
}

/** The link the row `patchRecentLink` would change holds now: null for none, undefined when there is no such row. */
export function recentLinkOf(list: RecentUploadList | undefined, paperId: string): PaperLink | null | undefined {
  const row = list?.uploads.find((u) => u.paperId === paperId && u.batchId != null && u.papers === 1)
  return row ? (row.link ?? null) : undefined
}

/** The link a batch holds for one paper: null for none, undefined when the paper is not in it. */
export function batchLinkOf(batch: Batch | undefined, paperId: string): PaperLink | null | undefined {
  const paper = batch?.papers.find((p) => p.paperId === paperId)
  return paper ? paper.link : undefined
}

/** A single-paper batch's row with its new link, and its names and ready counts worked out again. */
export function patchRecentLink(list: RecentUploadList, paperId: string, link: PaperLink | null): RecentUploadList {
  return {
    ...list,
    uploads: list.uploads.map((u) =>
      u.paperId === paperId && u.batchId != null && u.papers === 1
        ? { ...u, link, namesNeedYou: needsName(link) ? 1 : 0, readyToRelease: u.kind === "marked" && isLinked(link) ? 1 : 0 }
        : u,
    ),
  }
}

/** A batch with one paper's new link, and its two counts worked out again. */
export function patchBatchLink(batch: Batch, paperId: string, link: PaperLink | null): Batch {
  const papers = batch.papers.map((p) => (p.paperId === paperId ? { ...p, link } : p))
  return {
    ...batch,
    papers,
    namesNeedYou: papers.filter((p) => needsName(p.link)).length,
    readyToRelease: papers.filter((p) => p.status === "complete" && isLinked(p.link)).length,
  }
}
