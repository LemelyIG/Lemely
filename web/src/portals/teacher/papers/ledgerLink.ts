import type { PaperLink } from "@/lib/markingTypes"
import type { PaperLink as ListLink } from "@/lib/teacherTypes"

/** The list's link fields in the shape the marking screens' `linkLine` reads. */
export function toPaperLink(link: ListLink | null): PaperLink | null {
  if (!link?.state) return null
  return {
    state: link.state,
    student: link.studentId && link.studentName ? { studentId: link.studentId, displayName: link.studentName } : null,
  }
}
