/*
 * Every sentence "mark without the missing pages" shows a person, in one place.
 *
 * Wording is owner decisions 118 and 120 (2026-12-08), the approved short version, verbatim. It
 * must not change without a new decision. The server returns codes only; this file is where a code becomes
 * words. A code never changes when its wording does, and a wording never leaks into a code.
 *
 * What the words may never say (v17 §3.5 item 4): that missing questions are "left out of the
 * total", "removed from the score" or that only "supplied marks" count. A missing question is
 * marked zero, over the whole paper. No grade is ever promised either.
 *
 * Guards: `tests/unit/missingPagesCopy.test.ts` pins every line below and bans those phrases,
 * and `tests/test_missing_pages_copy.py` checks that every code the server can return is listed
 * here and that the result line is the one the stored report carries.
 */

export type MissingPagesRole = "student" | "teacher"

/**
 * Every code the missing-pages server can return, worded or not. Stable: the python guard reads
 * this list, so a code the server starts to return must be added here first.
 */
export const MISSING_PAGES_CODES = [
  "clearer_photos_needed",
  "answer_sheet_unsupported",
  "nothing_missing",
  "try_later",
  "could_not_start",
  "already_running",
  "pages_changed",
  "consent_changed",
  "regrade_first",
  "worker_lost",
  "queue_expired",
  "feature_off",
  "evidence_withdrawn",
  "missing_found_earlier",
  "missing_list_invalid",
  "hold_contradiction",
  "try_again",
] as const

export type MissingPagesCode = (typeof MISSING_PAGES_CODES)[number]

/** The line a result carries for a question on a missing page. The stored report says the same. */
export const RESULT_MISSING = "Missing page: scored 0."

/** Shown when we could not prove every page is here: nothing is listed, only the risk. */
export const CONSENT_MAYBE_MISSING = "Some pages may be missing. Anything we can't see scores 0."

/**
 * The consent line for a list we know. `range` is the questions as the screen writes them, for
 * example "4-6" or "4, 7, 9-10"; `count` is how many questions that is.
 *
 * One missing question reads in the singular (decision 120); the plural line of decision 118
 * stays for a range. The count picks the form, never the text of `range`.
 */
export function consentLine(range: string, count: number): string {
  return count === 1
    ? `Question ${range} is on a missing page. It'll score 0.`
    : `Questions ${range} are on missing pages. They'll score 0.`
}

interface Worded {
  text: string
  /** Who can ever see it. A code a role never receives has no line for that role. */
  roles: readonly MissingPagesRole[]
}

const BOTH: readonly MissingPagesRole[] = ["student", "teacher"]

/** The approved line of each worded code. */
const WORDED: Partial<Record<MissingPagesCode, Worded>> = {
  clearer_photos_needed: { text: "Some photos are unclear. Retake them or mark as usual.", roles: BOTH },
  answer_sheet_unsupported: { text: "We can't mark separate answer sheets.", roles: BOTH },
  nothing_missing: { text: "No pages missing. Mark as usual.", roles: BOTH },
  // Only the real daily limit. The claim fault below used to share this code (decision 120).
  try_later: { text: "No tries left today. Try tomorrow.", roles: BOTH },
  could_not_start: { text: "Couldn't start marking. Try again.", roles: BOTH },
  already_running: { text: "Already marking.", roles: BOTH },
  pages_changed: { text: "Your photos changed. Check them again.", roles: BOTH },
  consent_changed: { text: "The missing questions changed. Check again.", roles: BOTH },
  regrade_first: { text: "Mark this paper again first.", roles: ["teacher"] },
  worker_lost: { text: "Marking stopped. Nothing was saved.", roles: BOTH },
  queue_expired: { text: "Marking didn't start in time. Nothing was saved.", roles: BOTH },
  // A page names another paper.
  hold_contradiction: { text: "This page doesn't match your paper. Retake it.", roles: BOTH },
  // A lock wait ran out, or the job could not be handed on.
  try_again: { text: "Something went wrong. Try again in a moment.", roles: BOTH },
}

/**
 * Codes the screen has no approved line for. `feature_off` hides the option, and
 * `evidence_withdrawn`, `missing_found_earlier` and `missing_list_invalid` are holds an admin
 * reads. The caller shows its ordinary error for these. Anything listed here that later needs a
 * line must be worded by the owner first, then move to `WORDED`.
 */
export const UNWORDED_CODES: readonly MissingPagesCode[] = [
  "feature_off",
  "evidence_withdrawn",
  "missing_found_earlier",
  "missing_list_invalid",
]

/**
 * A map, not the object: a lookup by an arbitrary string ("constructor", "__proto__") must find
 * nothing, and a plain object would answer with its prototype.
 */
const WORDED_BY_CODE: ReadonlyMap<string, Worded> = new Map(Object.entries(WORDED) as [string, Worded][])

/** Every worded code, in the order of `MISSING_PAGES_CODES`. */
export const WORDED_CODES: readonly MissingPagesCode[] = MISSING_PAGES_CODES.filter((code) => WORDED_BY_CODE.has(code))

/**
 * The line for a code and a role, or `null` when there is none: an unknown code, an unworded one,
 * or one this role never receives. A caller that gets `null` shows its ordinary error instead of
 * inventing words.
 */
export function copyFor(code: string, role: MissingPagesRole): string | null {
  const entry = WORDED_BY_CODE.get(code)
  if (!entry || !entry.roles.includes(role)) return null
  return entry.text
}
