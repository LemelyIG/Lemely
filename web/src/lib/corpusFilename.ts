/**
 * Reads a Cambridge past-paper filename (`0580_s24_qp_22.pdf`) into the paper it
 * names, to prefill an upload. Anything that is not exactly a name the Python
 * side already knows is `null`: an empty form is better than a wrong paper.
 *
 * The conventions are `lemely/io/metadata.py` (question papers and mark
 * schemes), `lemely/io/ciegt.py` (thresholds, one-digit components) and the
 * paperscraper skill (the other document types, specimens, the year pivot).
 */

export type CorpusKind = "question_paper" | "mark_scheme" | "insert" | "source_pdf" | "other"

export type CorpusDocumentType = "qp" | "ms" | "sp" | "sm" | "in" | "ir" | "ci" | "sf" | "gt" | "er"

/** Enum values match the database's `SessionMonth`. */
export type CorpusSessionMonth = "feb_mar" | "may_june" | "oct_nov" | "specimen"

export interface PaperGuess {
  kind: CorpusKind
  documentType: CorpusDocumentType
  board: "caie"
  subjectCode: string
  sessionMonth: CorpusSessionMonth
  /** Null for specimens: a stored specimen paper has no session year. */
  sessionYear: number | null
  /** Null when the document covers the whole session (thresholds, reports). */
  paperNumber: number | null
  /** 0 for an unvaried paper; null exactly when `paperNumber` is. */
  paperVariant: number | null
}

interface DocumentRule {
  kind: CorpusKind
  /** Whether the name must end in a component, or must not. */
  component: boolean
  specimen?: boolean
  zip?: boolean
}

const DOCUMENTS: Record<CorpusDocumentType, DocumentRule> = {
  qp: { kind: "question_paper", component: true },
  ms: { kind: "mark_scheme", component: true },
  sp: { kind: "question_paper", component: true, specimen: true },
  sm: { kind: "mark_scheme", component: true, specimen: true },
  in: { kind: "insert", component: true },
  ir: { kind: "insert", component: true },
  ci: { kind: "other", component: true },
  sf: { kind: "other", component: true, zip: true },
  gt: { kind: "source_pdf", component: false },
  er: { kind: "other", component: false },
}

// Cambridge's own letters. Boundary keys swap "m" and "s"; never join on these.
const SESSIONS: Record<string, CorpusSessionMonth> = {
  m: "feb_mar",
  s: "may_june",
  w: "oct_nov",
  y: "specimen",
}

// The component is paper then variant. A leading zero is refused: "02" could be
// a padded paper 2 or paper 0.
const NAME = /^([0-9]{4})_([mswy])([0-9]{2})_(qp|ms|sp|sm|in|ir|ci|sf|gt|er)(?:_([1-9])([0-9])?)?\.(pdf|zip)$/

/** @param name a filename, or a path whose last segment is one */
export function parseCorpusFilename(name: string): PaperGuess | null {
  const match = NAME.exec(name.slice(name.lastIndexOf("/") + 1).toLowerCase())
  if (!match) return null
  const [, subjectCode, letter, yy, type, paper, variant, extension] = match
  const documentType = type as CorpusDocumentType
  const rule = DOCUMENTS[documentType]
  const sessionMonth = SESSIONS[letter]
  const specimen = sessionMonth === "specimen"
  if ((rule.specimen ?? false) !== specimen) return null
  if (rule.component !== (paper !== undefined)) return null
  if (extension === "zip" && !rule.zip) return null

  const shortYear = Number(yy)
  return {
    kind: rule.kind,
    documentType,
    board: "caie",
    subjectCode,
    sessionMonth,
    sessionYear: specimen ? null : shortYear + (shortYear >= 80 ? 1900 : 2000),
    paperNumber: rule.component ? Number(paper) : null,
    paperVariant: rule.component ? Number(variant ?? 0) : null,
  }
}
