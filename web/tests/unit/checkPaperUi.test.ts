import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { ChangePaperForm, keepSheetOnListboxEscape, sessionMonthsFor, toSubjectOptions, validYear } from "@/components/scan/ChangePaperSheet"
import { CheckPaper, shortSession } from "@/components/scan/CheckPaper"
import { ThemedSelect, typeaheadIndex } from "@/components/scan/ThemedSelect"
import { SharedFile } from "@/components/scan/SharedFile"
import type { DetectResult, PaperChoice } from "@/lib/markingTypes"
import { ApiError } from "@/lib/api"

const noop = (): void => undefined

const PAPER: DetectResult = {
  schemeSource: "official",
  paper: { subjectCode: "0580", subjectName: "Mathematics", paperNumber: 4, variant: 2, sessionMonth: "May/June", sessionYear: 2024, code: "0580/42" },
}

function check(over: Partial<Parameters<typeof CheckPaper>[0]> = {}): string {
  return renderToStaticMarkup(
    createElement(CheckPaper, {
      detect: PAPER, detecting: false, detectFailed: false, pageCount: 16, thumbs: [], emailVerified: true, starting: false, schemePending: false, onRetryDetect: noop,
      onConfirm: noop, onChange: noop, onUploadScheme: noop, onBack: noop, onDownload: noop, ...over,
    }),
  )
}

describe("shortSession", () => {
  it("maps the long month names to the short form", () => {
    expect(shortSession("May/June")).toBe("May/Jun")
    expect(shortSession("Oct/Nov")).toBe("Oct/Nov")
    expect(shortSession("Feb/Mar")).toBe("Feb/Mar")
    expect(shortSession("Specimen")).toBe("Specimen")
  })
})

describe("CheckPaper while a mark scheme uploads", () => {
  const primary = (html: string): string => html.match(/<button[^>]*btn[^>]*>[^<]*Yes, mark it<\/button>|<button[^>]*>[^<]*Adding your mark scheme…<\/button>/)?.[0] ?? ""

  it("holds the primary button, with themed pending copy, so a paid run cannot start without the scheme", () => {
    const html = check({ schemePending: true })
    expect(html).toContain("Adding your mark scheme…")
    expect(html).not.toContain("Yes, mark it")
    expect(primary(html)).toContain("disabled")
  })

  it("is live again once the upload has settled", () => {
    const html = check({ schemePending: false })
    expect(html).toContain("Yes, mark it")
    expect(primary(html)).not.toContain("disabled")
  })

  it("holds Upload mark scheme too, so it cannot be sent twice", () => {
    const html = check({ detect: { schemeSource: "none", paper: PAPER.paper }, schemePending: true })
    expect(html).toContain("Adding your mark scheme…")
    expect(html).not.toContain(">Upload mark scheme<")
  })
})

describe("CheckPaper outside the subject's window", () => {
  const TOO_OLD = "We mark papers from 2019 onwards. Try a more recent paper."
  // Biology and Chemistry start in 2023 (owner decision 149): the server names the year, the
  // screen shows the sentence as it is.
  const TOO_OLD_2023 = "We mark papers from 2023 onwards. Try a more recent paper."
  const TOO_NEW = "The mark scheme for this paper isn't out yet. Try again after it's published."
  const refused = (refusal: string, schemeSource: DetectResult["schemeSource"] = "none"): string =>
    check({ detect: { schemeSource, paper: PAPER.paper, refusal } })

  it.each([TOO_OLD, TOO_OLD_2023, TOO_NEW])("says %s instead of 'no mark scheme', and offers only a change of paper", (sentence) => {
    const html = refused(sentence)
    expect(html).toContain("0580/42")
    expect(html).toContain(sentence.replaceAll("'", "&#x27;"))
    expect(html).toContain("No, change paper")
    expect(html).not.toContain("We don’t have the mark scheme")
    expect(html).not.toContain("Upload mark scheme")
    expect(html).not.toContain("Yes, mark it")
  })

  it("holds back the run even when a scheme is on file", () => {
    const html = refused(TOO_OLD, "official")
    expect(html).toContain("No, change paper")
    expect(html).not.toContain("Yes, mark it")
  })

  it("shows no refusal while a new read is under way, even if an earlier one is held", () => {
    const html = check({ detect: { schemeSource: "official", paper: PAPER.paper, refusal: TOO_OLD }, detecting: true })
    expect(html).toContain("Finding your paper")
    expect(html).not.toContain("Try a more recent paper")
    expect(html).not.toContain("No, change paper")
  })

  it("shows no refusal for a paper inside the window", () => {
    const html = check({ detect: { ...PAPER, refusal: null } })
    expect(html).toContain("Yes, mark it")
    expect(html).not.toContain("No, change paper")
  })
})

describe("CheckPaper", () => {
  it("shows the paper found and both choices", () => {
    const html = check()
    expect(html).toContain("Check your paper")
    expect(html).toContain("0580/42")
    expect(html).toContain("May/Jun 2024")
    expect(html).toContain("Yes, mark it")
    expect(html).toContain("No, change it")
    expect(html).toContain("16 pages")
  })

  it("shows a busy card while detecting and blocks confirming", () => {
    const html = check({ detect: null, detecting: true })
    expect(html).toContain("Finding your paper")
    expect(html).toContain('aria-busy="true"')
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Yes, mark it|<button[^>]*disabled[^>]*>Choose paper/)
  })

  it("offers to upload a scheme when there is none, and hides download", () => {
    const html = check({ detect: { ...PAPER, schemeSource: "none" } })
    expect(html).toContain("We don’t have the mark scheme")
    expect(html).toContain("Upload mark scheme")
    expect(html).toContain("No, change paper")
    expect(html).not.toContain("Download scan as PDF")
    expect(html).not.toContain("Yes, mark it")
  })

  it("names a failed request as ours, offers Try again first, then Choose paper", () => {
    const html = check({ detect: null, detectFailed: true })
    expect(html).toContain("We couldn’t check your paper just now.")
    expect(html).not.toContain("couldn’t identify")
    expect(html).not.toContain("Let’s find your paper.")
    expect(html.indexOf("Try again")).toBeGreaterThan(-1)
    expect(html.indexOf("Try again")).toBeLessThan(html.indexOf("Choose paper"))
    expect(html).toMatch(/bg-primary[^>]*>Try again<\/button><button[^>]*bg-primary-container[^>]*>Choose paper/)
  })

  it("shows the payment notice when detection returns 402", () => {
    const error = new ApiError(402, "402", undefined, undefined, { error: "usage_blocked", reason: "insufficient_credits", estimate: [40, 120] })
    const html = check({ detect: null, detectFailed: true, detectError: error })
    expect(html).toContain('data-testid="usage-blocked-notice"')
    expect(html).toContain('data-reason="insufficient_credits"')
    expect(html).toContain("Try again")
    expect(html).not.toContain("Choose paper")
    expect(html).not.toContain("We couldn’t check your paper just now.")
  })

  it("keeps the unreadable copy and one Choose paper button when the pages cannot be identified", () => {
    const html = check({ detect: { schemeSource: "unknown", paper: null } })
    expect(html).toContain("Let’s find your paper.")
    expect(html).toContain("We couldn’t identify it from these pages. You can choose it yourself.")
    expect(html).toContain("Choose paper")
    expect(html).not.toContain("Try again")
  })

  it("shows the busy card, not the failure, while a retry runs", () => {
    const html = check({ detect: null, detectFailed: true, detecting: true })
    expect(html).not.toContain("We couldn’t check your paper just now.")
  })

  it("counts pages as 6 of 16 once the detected paper says how many it has, and shows the missing ones", () => {
    const short: DetectResult = { ...PAPER, paper: { ...PAPER.paper!, expectedPages: 16 } }
    const html = check({ detect: short, pageCount: 6, thumbs: ["blob:a", "blob:b"] })
    expect(html).toContain("6 of 16")
    expect(html).toContain("10 pages are missing from this scan.")
    expect(html).toContain("Questions on those pages won’t be marked. Add them so every question is.")
    expect(html.match(/border-dashed/g)).toHaveLength(10)
    expect(html).not.toContain("-rotate-4")
  })

  it("says only 6 pages before detection, and nothing is missing when the scan is complete", () => {
    expect(check({ detect: null, detecting: true, pageCount: 6 })).toContain("6 pages")
    const full: DetectResult = { ...PAPER, paper: { ...PAPER.paper!, expectedPages: 16 } }
    const html = check({ detect: full, pageCount: 16 })
    expect(html).toContain("16 pages")
    expect(html).not.toContain("missing from this scan")
  })

  it("holds marking until the email is verified", () => {
    const html = check({ emailVerified: false })
    expect(html).toContain("Verify your email to start marking.")
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Yes, mark it/)
  })

  it("uses no raw pixel type or radius", () => {
    expect(check()).not.toMatch(/text-\[\d+px\]|rounded-\[\d+px\]/)
  })
})

describe("ChangePaperForm", () => {
  const subjects = [
    { code: "0580", name: "Mathematics", papers: [{ number: 2 }, { number: 4 }] },
    { code: "0625", name: "Physics", papers: [{ number: 1 }] },
  ]
  const form = (over: Partial<Parameters<typeof ChangePaperForm>[0]> = {}): string =>
    renderToStaticMarkup(createElement(ChangePaperForm, { subjects, initial: null, onChosen: noop, pending: false, error: null, ...over }))

  it("shows all four pickers on one screen with a single Use this paper button", () => {
    const html = form()
    for (const label of ["Subject", "Paper", "Variant", "Session", "Year"]) expect(html).toContain(label)
    expect(html.match(/aria-haspopup="listbox"/g)).toHaveLength(4)
    expect(html).toContain("Mathematics · 0580")
    expect(html).toContain("Paper 2")
    expect(html).toContain("Variant 1")
    expect(html).toContain("May/June")
    expect(html.match(/Use this paper/g)).toHaveLength(1)
    expect(html).not.toContain("Continue")
    expect(html).not.toContain("Step 1 of 4")
    expect(html).not.toContain("Back")
  })

  it("is pre-filled from the detected paper, so only the wrong row needs changing", () => {
    const html = form({ initial: { subjectCode: "0580", paperNumber: 4, variant: 2, sessionMonth: "Oct/Nov", sessionYear: 2023 } })
    expect(html).toContain("Paper 4")
    expect(html).toContain("Variant 2")
    expect(html).toContain("Oct/Nov")
    expect(html).toMatch(/<input[^>]*value="2023"/)
    expect(html).not.toMatch(/<button[^>]*\sdisabled=""[^>]*>Use this paper/)
  })

  it("names a bad year and holds the button, but a specimen needs no year", () => {
    const bad = form({ initial: { subjectCode: "0580", paperNumber: 4, variant: 1, sessionMonth: "May/June", sessionYear: 1800 } })
    expect(bad).toContain("Enter a four-digit year, such as 2024.")
    expect(bad).toMatch(/<button[^>]*\sdisabled=""[^>]*>Use this paper/)
    const specimen = form({ initial: { subjectCode: "0580", paperNumber: 4, variant: 1, sessionMonth: "Specimen", sessionYear: null } })
    expect(specimen).not.toContain("Enter a four-digit year")
    expect(specimen).not.toMatch(/<button[^>]*\sdisabled=""[^>]*>Use this paper/)
  })

  it("shows the error and disables while pending", () => {
    const html = form({ error: "That paper isn’t on our list.", pending: true })
    expect(html).toContain("isn’t on our list")
    expect(html).toMatch(/<button[^>]*\sdisabled=""[^>]*>Use this paper/)
  })

  it("tells the student when there are no subjects to pick from", () => {
    expect(form({ subjects: [] })).toContain("We couldn’t load the subject list")
  })
})

describe("SharedFile", () => {
  const html = renderToStaticMarkup(
    createElement(SharedFile, { file: new File([new Uint8Array(2048)], "paper-4.pdf", { type: "application/pdf" }), onCheck: noop, onCancel: noop }),
  )
  it("names the file with its size and offers the two exits", () => {
    expect(html).toContain("Mark this paper?")
    expect(html).toContain("paper-4.pdf")
    expect(html).toContain("2 KB")
    expect(html).toContain("Check pages")
    expect(html).toContain("Cancel")
  })
})

describe("ChangePaperForm controls", () => {
  const subjects = [{ code: "0580", name: "Mathematics", papers: [{ number: 2 }, { number: 4 }] }]
  it("renders no native select", () => {
    const html = renderToStaticMarkup(createElement(ChangePaperForm, { subjects, initial: null, onChosen: noop, pending: false, error: null }))
    expect(html).not.toContain("<select")
    expect(html).toContain('aria-haspopup="listbox"')
  })
})

describe("ThemedSelect", () => {
  const opts = [{ value: "a", label: "Alpha" }, { value: "b", label: "Beta" }]
  const sel = (defaultOpen: boolean): string =>
    renderToStaticMarkup(createElement(ThemedSelect, { label: "Letter", value: "b", options: opts, onChange: noop, defaultOpen }))
  it("is a closed button until opened", () => {
    const html = sel(false)
    expect(html).toContain('aria-expanded="false"')
    expect(html).not.toContain('role="listbox"')
  })
  it("opens a listbox with the selected option marked and an active descendant", () => {
    const html = sel(true)
    expect(html).toContain('role="listbox"')
    expect(html).toContain('aria-activedescendant')
    expect(html).toMatch(/aria-selected="true"[^>]*>(?:<span[^>]*>)?Beta/)
    expect(html).not.toMatch(/\[\d+px\]/)
  })
})

describe("ChangePaperForm retry", () => {
  const render = (onRetry?: () => void): string =>
    renderToStaticMarkup(createElement(ChangePaperForm, { subjects: [], initial: null, onChosen: noop, pending: false, error: null, onRetry }))
  it("offers Try again when the subject list is missing and a retry is wired", () => {
    expect(render(noop)).toContain("Try again")
    expect(render()).not.toContain("Try again")
  })
})

describe("fix round", () => {
  const subjects = [
    { code: "0580", name: "Mathematics", papers: [{ number: 2 }, { number: 4 }] },
    { code: "0625", name: "Physics", papers: [{ number: 1 }] },
  ]
  const form = (over: Partial<Parameters<typeof ChangePaperForm>[0]> = {}): string =>
    renderToStaticMarkup(createElement(ChangePaperForm, { subjects, initial: null, onChosen: noop, pending: false, error: null, ...over }))

  it("I1: Escape inside a listbox does not dismiss the sheet", () => {
    let prevented = false
    const inList = { target: { closest: (q: string) => (q === '[role="listbox"]' ? {} : null) }, preventDefault: () => { prevented = true } }
    keepSheetOnListboxEscape(inList as unknown as Event)
    expect(prevented).toBe(true)
    prevented = false
    const outside = { target: { closest: () => null }, preventDefault: () => { prevented = true } }
    keepSheetOnListboxEscape(outside as unknown as Event)
    expect(prevented).toBe(false)
  })

  it("I2: loading shows a busy skeleton, never the failure alert", () => {
    const html = form({ subjects: [], loading: true })
    expect(html).toContain('aria-busy="true"')
    expect(html).not.toContain('role="alert"')
  })

  it("I2: trigger is never blank when the initial subject is not in the list", () => {
    const html = form({ initial: { subjectCode: "", paperNumber: 1, variant: 1, sessionMonth: "May/June", sessionYear: 2024 } })
    expect(html).toContain("Mathematics · 0580")
  })

  it("disables the select while pending", () => {
    expect(form({ pending: true })).toMatch(/<button[^>]*aria-haspopup="listbox"[^>]*disabled|<button[^>]*disabled[^>]*aria-haspopup="listbox"/)
  })

  it("year must be 1900-2100", () => {
    expect(validYear(1899)).toBe(false)
    expect(validYear(1900)).toBe(true)
    expect(validYear(2100)).toBe(true)
    expect(validYear(2101)).toBe(false)
    expect(validYear(null)).toBe(false)
  })

  it("typeahead finds the next option starting with the typed text", () => {
    const o = [{ value: "a", label: "Alpha" }, { value: "b", label: "Beta" }, { value: "c", label: "Bravo" }]
    expect(typeaheadIndex(o, "b", 0)).toBe(1)
    expect(typeaheadIndex(o, "b", 1)).toBe(2)
    expect(typeaheadIndex(o, "br", 0)).toBe(2)
    expect(typeaheadIndex(o, "z", 0)).toBe(-1)
  })

  it("paper code uses the display token and the fan mirrors in RTL with unique keys", () => {
    const html = check({ thumbs: ["x", "x", "x"] })
    expect(html).toContain("text-display-lg")
    expect(html).not.toContain("text-4xl")
    expect(html).toContain("rtl:rotate-4")
  })
})

describe("sessionMonthsFor", () => {
  const CAMBRIDGE = ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]
  const PEARSON = [...CAMBRIDGE, "January"]

  it("offers a Cambridge subject its four sessions, in order, and never January", () => {
    expect(sessionMonthsFor({ sessionMonths: CAMBRIDGE })).toEqual(CAMBRIDGE)
    expect(sessionMonthsFor({ sessionMonths: CAMBRIDGE })).not.toContain("January")
  })

  it("offers a Pearson subject January after the four, so a Jan 2019-2023 sitting can be picked by hand", () => {
    expect(sessionMonthsFor({ sessionMonths: PEARSON })).toEqual(PEARSON)
  })

  it("falls back to the Cambridge four without a server list", () => {
    expect(sessionMonthsFor(undefined)).toEqual(CAMBRIDGE)
    expect(sessionMonthsFor({})).toEqual(CAMBRIDGE)
    expect(sessionMonthsFor({ sessionMonths: [] })).toEqual(CAMBRIDGE)
  })

  const pearson = { code: "4MA1", name: "Mathematics A", papers: [{ number: 1 }], sessionMonths: PEARSON }
  const cambridge = { code: "0580", name: "Mathematics", papers: [{ number: 1 }], sessionMonths: CAMBRIDGE }
  const form = (subjects: typeof pearson[], month: PaperChoice["sessionMonth"]) =>
    renderToStaticMarkup(
      createElement(ChangePaperForm, {
        subjects,
        initial: { subjectCode: subjects[0].code, paperNumber: 1, variant: 2, sessionMonth: month, sessionYear: 2019 },
        onChosen: noop, pending: false, error: null,
      }),
    )

  it("keeps a January 2019 Pearson paper selected as January in the form", () => {
    expect(form([pearson], "January")).toContain("January")
  })

  it("never shows January for a Cambridge subject, even when a misread cover said January", () => {
    const html = form([cambridge], "January")
    expect(html).not.toContain("January")
    expect(html).toContain("May/June")
  })
})

describe("toSubjectOptions", () => {
  const subject = { code: "0580", name: "Mathematics", board: "caie", qualificationLevel: "igcse", papers: [{ number: 1, name: "Paper 1", tier: null, practical: false }], topics: [] }

  it("reads each subject's session labels from the server list", () => {
    const [option] = toSubjectOptions([{ ...subject, sessionMonths: [{ value: "may_june", label: "May/June" }, { value: "january", label: "January" }] }])
    expect(option.sessionMonths).toEqual(["May/June", "January"])
    expect(option.papers).toEqual([{ number: 1 }])
  })

  it("does not throw when an older server sends no sessionMonths, and the sheet falls back to Cambridge's four", () => {
    // A new page can meet an old API during a rolling deploy: the field is simply absent.
    const [option] = toSubjectOptions([subject] as never)
    expect(option.sessionMonths).toBeUndefined()
    expect(sessionMonthsFor(option)).toEqual(["May/June", "Oct/Nov", "Feb/Mar", "Specimen"])
  })

  it("is empty before the reference has loaded", () => {
    expect(toSubjectOptions(undefined)).toEqual([])
  })
})
