import { describe, expect, it } from "vitest"
import { parseCorpusFilename, type PaperGuess } from "@/lib/corpusFilename"

const may24 = {
  board: "caie",
  subjectCode: "0580",
  sessionMonth: "may_june",
  sessionYear: 2024,
} as const

const KNOWN: [string, PaperGuess][] = [
  ["0580_s24_qp_22.pdf", { ...may24, kind: "question_paper", documentType: "qp", paperNumber: 2, paperVariant: 2 }],
  ["0580_s24_ms_41.pdf", { ...may24, kind: "mark_scheme", documentType: "ms", paperNumber: 4, paperVariant: 1 }],
  ["0580_s24_in_22.pdf", { ...may24, kind: "insert", documentType: "in", paperNumber: 2, paperVariant: 2 }],
  ["0580_s24_ir_22.pdf", { ...may24, kind: "insert", documentType: "ir", paperNumber: 2, paperVariant: 2 }],
  ["0580_s24_ci_52.pdf", { ...may24, kind: "other", documentType: "ci", paperNumber: 5, paperVariant: 2 }],
  ["0580_s24_sf_31.zip", { ...may24, kind: "other", documentType: "sf", paperNumber: 3, paperVariant: 1 }],
  ["0580_s24_sf_31.pdf", { ...may24, kind: "other", documentType: "sf", paperNumber: 3, paperVariant: 1 }],
  ["0580_s24_gt.pdf", { ...may24, kind: "source_pdf", documentType: "gt", paperNumber: null, paperVariant: null }],
  ["0580_s24_er.pdf", { ...may24, kind: "other", documentType: "er", paperNumber: null, paperVariant: null }],
  // One digit is an unvaried paper, stored as variant 0 (`ciegt.parse_component`).
  ["0580_s24_qp_2.pdf", { ...may24, kind: "question_paper", documentType: "qp", paperNumber: 2, paperVariant: 0 }],
]

describe("parseCorpusFilename", () => {
  it.each(KNOWN)("reads %s", (name, guess) => {
    expect(parseCorpusFilename(name)).toEqual(guess)
  })

  it.each([
    ["m", "feb_mar"],
    ["s", "may_june"],
    ["w", "oct_nov"],
  ])("maps the Cambridge session letter %s to %s", (letter, month) => {
    expect(parseCorpusFilename(`0625_${letter}23_qp_12.pdf`)?.sessionMonth).toBe(month)
  })

  it.each([
    ["00", 2000],
    ["79", 2079],
    ["80", 1980],
    ["98", 1998],
  ])("pivots the two-digit year %s to %i", (yy, year) => {
    expect(parseCorpusFilename(`0625_w${yy}_qp_12.pdf`)?.sessionYear).toBe(year)
  })

  it("gives specimens no session year, as the papers table does", () => {
    const specimen = {
      board: "caie",
      subjectCode: "0580",
      sessionMonth: "specimen",
      sessionYear: null,
      paperNumber: 1,
    }
    expect(parseCorpusFilename("0580_y22_sp_1.pdf")).toEqual({
      ...specimen,
      kind: "question_paper",
      documentType: "sp",
      paperVariant: 0,
    })
    expect(parseCorpusFilename("0580_y22_sm_12.pdf")).toEqual({
      ...specimen,
      kind: "mark_scheme",
      documentType: "sm",
      paperVariant: 2,
    })
  })

  it("ignores case and leading folders, as the Python parser does", () => {
    expect(parseCorpusFilename("Maths/2024/0580_S24_QP_22.PDF")).toEqual(parseCorpusFilename("0580_s24_qp_22.pdf"))
  })

  it.each([
    "",
    "notes.pdf",
    "0580.pdf",
    "0580_s24_qp_22", // no extension
    "0580_s24_qp_22.docx",
    "0580_s24_qp_22.zip", // only source files travel as ZIPs
    "0580_s24_qp_22.pdf.exe",
    "0580_s24_qp_22.pdf\n",
    " 0580_s24_qp_22.pdf",
    "0580_s24_qp_22_solved.pdf",
    "0580_s24_qp_22 (1).pdf",
    "0580_s24_qp.pdf", // which paper?
    "0580_s24_ms.pdf",
    "0580_s24_in.pdf",
    "0580_s24_qp_123.pdf",
    "0580_s24_qp_02.pdf", // paper 0, or paper 2 padded?
    "0580_s24_qp_0.pdf",
    "0580_s24_gt_22.pdf", // thresholds cover a session, not a paper
    "0580_s24_er_22.pdf",
    "0580_s2024_qp_22.pdf",
    "0580_x24_qp_22.pdf",
    "580_s24_qp_22.pdf",
    "00580_s24_qp_22.pdf",
    "0580-s24-qp-22.pdf",
    "0580_s24_cp_22.pdf", // no Python code or doc knows this type
    "0580_s24_zz_22.pdf",
    "0580_s24_sp_1.pdf", // a specimen has no real session
    "0580_w24_sm_1.pdf",
    "0580_y22_qp_12.pdf", // "y" alone means undated or specimen
    "0580_y22_gt.pdf",
    "0580_y22_sp.pdf",
    "dir\\0580_s24_qp_22.pdf",
    "0580_s24_qp_22.pdf/",
    "٠٥٨٠_s24_qp_22.pdf",
  ])("refuses to guess %j", (name) => {
    expect(parseCorpusFilename(name)).toBeNull()
  })
})
