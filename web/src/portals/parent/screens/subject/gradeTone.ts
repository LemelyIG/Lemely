const TEXT: Record<string, string> = {
  "A*": "text-grade-a-star",
  A: "text-grade-a",
  B: "text-grade-b",
  C: "text-grade-c-shell",
  D: "text-grade-d",
  E: "text-grade-e",
  F: "text-grade-f",
  G: "text-grade-g",
  U: "text-grade-u",
}

/** Grade letter colour. C uses the darker shell tone for text contrast, as the live grade badge does. */
export function gradeTextClass(grade: string): string {
  return TEXT[grade] ?? "text-on-surface-variant"
}
