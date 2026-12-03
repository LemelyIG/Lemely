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

/** One marked paper's read-only result, addressed by its attempt id (`SubjectPaper.attemptId`). */
export function parentPaperPath(childId: string, attemptId: string): string {
  return `${childBase(childId)}/papers/${encodeURIComponent(attemptId)}`
}

export const PARENT_EMAILS_PATH = "/parent/emails"
