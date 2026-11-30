import { markerScored } from "@/lib/markingConfidence"
import type { QuestionResult } from "@/lib/studentTypes"

/**
 * Moved verbatim from the old `PaperResult.tsx` (US-038/US-039, task #36): a
 * question no method marked reads "not marked", never the raw token.
 */
export function markerSourceLabel(source: QuestionResult["markerSource"]): string {
  return markerScored(source) ? source : "not marked"
}
