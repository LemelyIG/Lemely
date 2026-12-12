import type { PaperChoice, PaperFound } from "@/lib/markingTypes"

/** The paper the check screen shows, as the choice that names it again (a kept paper, or the picker's first values). */
export function choiceOf(paper: PaperFound): PaperChoice {
  return {
    subjectCode: paper.subjectCode,
    paperNumber: paper.paperNumber,
    variant: paper.variant,
    sessionMonth: paper.sessionMonth as PaperChoice["sessionMonth"],
    sessionYear: paper.sessionYear,
  }
}

/** A session year is four digits in a plausible range. */
export function validYear(year: number | null | undefined): boolean {
  return typeof year === "number" && year >= 1900 && year <= 2100
}
