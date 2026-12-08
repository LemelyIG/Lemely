import { readFileSync } from "node:fs"
import { resolve } from "node:path"
import { describe, expect, it } from "vitest"

import {
  CONSENT_MAYBE_MISSING,
  MISSING_PAGES_CODES,
  RESULT_MISSING,
  UNWORDED_CODES,
  WORDED_CODES,
  consentLine,
  copyFor,
} from "@/lib/missingPagesCopy"
import {
  findBannedWords,
  findEmDashes,
  findExclamationMarks,
  // @ts-expect-error: plain .mjs gate script, no type declarations by design.
} from "../../scripts/check_copy.mjs"

/*
 * Owner decisions 118 and 120 (2026-12-08): the approved wording of "mark without the missing
 * pages", written out a second time here on purpose. Editing the module alone must fail this file, so a
 * change of words is always a change of decision.
 */
const APPROVED = {
  consent: "Questions 4-6 are on missing pages. They'll score 0.",
  consentOne: "Question 5 is on a missing page. It'll score 0.",
  maybeMissing: "Some pages may be missing. Anything we can't see scores 0.",
  result: "Missing page: scored 0.",
  codes: {
    clearer_photos_needed: "Some photos are unclear. Retake them or mark as usual.",
    answer_sheet_unsupported: "We can't mark separate answer sheets.",
    nothing_missing: "No pages missing. Mark as usual.",
    try_later: "No tries left today. Try tomorrow.",
    could_not_start: "Couldn't start marking. Try again.",
    already_running: "Already marking.",
    pages_changed: "Your photos changed. Check them again.",
    consent_changed: "The missing questions changed. Check again.",
    regrade_first: "Mark this paper again first.",
    worker_lost: "Marking stopped. Nothing was saved.",
    queue_expired: "Marking didn't start in time. Nothing was saved.",
    hold_contradiction: "This page doesn't match your paper. Retake it.",
    try_again: "Something went wrong. Try again in a moment.",
  },
} as const

/** What the words may never say (v17 §3.5 item 4), and any promise of a grade. */
const BANNED: readonly RegExp[] = [
  /left out of the total/i,
  /removed from the (?:score|total|mark)/i,
  /supplied marks? only/i,
  /\bgrades?\b/i,
]

/** Every banned phrase found in a text. The guard under test: planted text must be caught. */
function bannedIn(text: string): string[] {
  return BANNED.filter((re) => re.test(text)).map((re) => re.source)
}

function allCopy(): string[] {
  const lines = [CONSENT_MAYBE_MISSING, RESULT_MISSING, consentLine("4-6", 3), consentLine("4", 1)]
  for (const role of ["student", "teacher"] as const) {
    for (const code of MISSING_PAGES_CODES) {
      const line = copyFor(code, role)
      if (line !== null) lines.push(line)
    }
  }
  return lines
}

describe("the approved wording", () => {
  it("is exactly decisions 118 and 120, line by line", () => {
    expect(consentLine("4-6", 3)).toBe(APPROVED.consent)
    expect(consentLine("5", 1)).toBe(APPROVED.consentOne)
    expect(CONSENT_MAYBE_MISSING).toBe(APPROVED.maybeMissing)
    expect(RESULT_MISSING).toBe(APPROVED.result)
    for (const [code, text] of Object.entries(APPROVED.codes)) {
      expect(copyFor(code, "teacher"), code).toBe(text)
    }
  })

  it("words exactly the approved codes and no other", () => {
    expect([...WORDED_CODES].sort()).toEqual(Object.keys(APPROVED.codes).sort())
  })

  it("shows a student every line except the teacher's", () => {
    for (const [code, text] of Object.entries(APPROVED.codes)) {
      expect(copyFor(code, "student"), code).toBe(code === "regrade_first" ? null : text)
    }
  })

  it("takes the question list from the screen and keeps the plural wording for two or more", () => {
    expect(consentLine("4, 7, 9-10", 4)).toBe("Questions 4, 7, 9-10 are on missing pages. They'll score 0.")
    expect(consentLine("2-3", 2)).toBe("Questions 2-3 are on missing pages. They'll score 0.")
  })

  it("words one missing question in the singular (decision 120), chosen by the count", () => {
    expect(consentLine("5", 1)).toBe("Question 5 is on a missing page. It'll score 0.")
    expect(consentLine("12", 1)).toBe("Question 12 is on a missing page. It'll score 0.")
    expect(consentLine("5", 2)).toBe("Questions 5 are on missing pages. They'll score 0.")
    expect(consentLine("4-6", 3)).not.toBe(APPROVED.consentOne)
  })

  it("keeps the daily-limit line for try_later alone and words the start fault apart", () => {
    expect(copyFor("try_later", "student")).toBe("No tries left today. Try tomorrow.")
    expect(copyFor("could_not_start", "student")).toBe("Couldn't start marking. Try again.")
    expect(copyFor("could_not_start", "teacher")).toBe("Couldn't start marking. Try again.")
    expect(MISSING_PAGES_CODES).toContain("could_not_start")
    expect(copyFor("could_not_start", "student")).not.toBe(copyFor("try_later", "student"))
  })
})

describe("the codes", () => {
  it("has no duplicate", () => {
    expect(new Set(MISSING_PAGES_CODES).size).toBe(MISSING_PAGES_CODES.length)
  })

  it("gives every code a line or an explicit reason to have none", () => {
    for (const code of MISSING_PAGES_CODES) {
      const worded = WORDED_CODES.includes(code)
      const unworded = UNWORDED_CODES.includes(code)
      expect(worded !== unworded, `${code} must be worded or listed as unworded, never both`).toBe(true)
    }
    expect(UNWORDED_CODES.every((code) => MISSING_PAGES_CODES.includes(code))).toBe(true)
  })

  it("returns no line for an unworded code, an unknown one, or a prototype name", () => {
    for (const code of UNWORDED_CODES) expect(copyFor(code, "student"), code).toBeNull()
    for (const code of ["", "nope", "constructor", "__proto__", "toString", "hasOwnProperty"]) {
      expect(copyFor(code, "student"), code).toBeNull()
    }
  })

  it("keeps the code names stable", () => {
    expect([...MISSING_PAGES_CODES].sort()).toEqual(
      [
        ...Object.keys(APPROVED.codes),
        "evidence_withdrawn",
        "feature_off",
        "missing_found_earlier",
        "missing_list_invalid",
      ].sort(),
    )
  })
})

describe("what the words may never say", () => {
  it("is absent from every line", () => {
    for (const line of allCopy()) expect(bannedIn(line), line).toEqual([])
  })

  it("goes red when a banned phrase is planted in the consent line", () => {
    const planted = "Questions 4-6 are left out of the total. They'll score 0."
    expect(bannedIn(planted)).not.toEqual([])
  })

  it("catches each banned phrase", () => {
    expect(bannedIn("These are left out of the total.")).not.toEqual([])
    expect(bannedIn("Removed from the score.")).not.toEqual([])
    expect(bannedIn("Supplied marks only count.")).not.toEqual([])
    expect(bannedIn("Your grade is not affected.")).not.toEqual([])
    expect(bannedIn("They'll score 0.")).toEqual([])
  })

  it("names no grade, even by accident", () => {
    expect(allCopy().join(" ")).not.toMatch(/grade/i)
  })

  it("never ends a line with an exclamation mark or uses a dash as punctuation", () => {
    for (const line of allCopy()) {
      expect(line, line).not.toMatch(/!|—|–/)
    }
  })
})

describe("the copy gate (check:copy) covers this file", () => {
  const path = resolve(__dirname, "../../src/lib/missingPagesCopy.ts")
  const source = readFileSync(path, "utf8")

  it("lives under src/ as a .ts file, which is what check_copy.mjs walks", () => {
    expect(path).toMatch(/\/web\/src\/.+\.ts$/)
  })

  it("finds no em-dash, exclamation mark or never-say word in the real file", () => {
    expect(findEmDashes(source)).toEqual([])
    expect(findExclamationMarks(source)).toEqual([])
    expect(findBannedWords(source)).toEqual([])
  })

  it("would flag a planted exclamation mark in the same file", () => {
    const planted = source.replace("Already marking.", "Already marking!")
    expect(planted).not.toBe(source)
    expect(findExclamationMarks(planted).length).toBeGreaterThan(0)
  })

  it("would flag a planted em dash in the same file", () => {
    const planted = source.replace("Already marking.", "Already marking — wait.")
    expect(findEmDashes(planted).length).toBeGreaterThan(0)
  })
})
