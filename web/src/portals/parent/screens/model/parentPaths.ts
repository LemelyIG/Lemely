/*
 * L11 · the parent screens' links in one place. The child base and the Topics
 * target come from the F1 shell (`shellModel.childBase`), so a link and its tab
 * can never drift apart.
 */

import { childBase } from "@/portals/parent/shellModel"

export function parentOverviewPath(childId: string): string {
  return childBase(childId)
}

export function parentSubjectPath(childId: string, code: string): string {
  return `${childBase(childId)}/subjects/${encodeURIComponent(code)}`
}

export function parentTopicsPath(childId: string, subjectCode?: string): string {
  const base = `${childBase(childId)}/topics`
  return subjectCode ? `${base}?subject=${encodeURIComponent(subjectCode)}` : base
}

/** One marked paper, addressed by its result id (the record's place in the child's history). */
export function parentPaperPath(childId: string, resultId: string): string {
  return `${childBase(childId)}/papers/${encodeURIComponent(resultId)}`
}

export const PARENT_EMAILS_PATH = "/parent/emails"
