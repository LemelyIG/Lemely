/* Hallmark · pre-emit critique: P4 H4 E4 S3 R4 V4 */
import { cn } from "@/lib/utils"
import { GRADE_BG } from "../papersViewModel"

/** The jewel grade chip (mock .gch / .gch.lg): always the letter on the grade colour. */
export function GradeChip({ grade, size = "md" }: { grade: string; size?: "md" | "lg" }) {
  return (
    <span
      role="img"
      aria-label={`Grade ${grade}`}
      className={cn(
        "inline-grid flex-none place-items-center font-display font-extrabold",
        !GRADE_BG[grade] ? "text-on-surface dark:text-inverse-surface"
          : ["B", "C", "D"].includes(grade) ? "text-inverse-surface dark:text-surface"
            : "text-on-primary dark:text-inverse-surface",
        size === "lg" ? "h-14 min-w-16 rounded-[14px] text-[32px]" : "h-7 min-w-[34px] rounded-[9px] px-[7px] text-[15px]",
        GRADE_BG[grade] ?? "bg-outline",
      )}
    >
      {grade}
    </span>
  )
}
