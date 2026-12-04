import { relativeTime } from "@/lib/utils"
import type { StudentDetailDates } from "./StudentDetailView"

/**
 * The teacher's dates for the shared student view: relative times, as the screen has always shown them. Kept out
 * of `StudentDetailView.tsx` so that file exports only components (`react/only-export-components`).
 */
export const teacherDates: StudentDetailDates = {
  activeSummary: (lastActiveAt) =>
    lastActiveAt ? `active ${relativeTime(lastActiveAt)}` : "never active",
  lastActive: (lastActiveAt) => (lastActiveAt ? relativeTime(lastActiveAt) : "Never"),
  chartLabel: (recordedAt) =>
    new Date(recordedAt).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
  tableDate: (recordedAt) =>
    new Date(recordedAt).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    }),
  recorded: (recordedAt) => relativeTime(recordedAt),
}
