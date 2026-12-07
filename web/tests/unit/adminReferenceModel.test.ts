import { describe, expect, it } from "vitest"
import type { ChangeRow, ReferenceRow } from "@/lib/adminReference"
import {
  cellText,
  changedFields,
  columnsFor,
  countStates,
  COVERAGE_LABEL,
  coverageText,
  EXPORT_FORMATS,
  hasCoverage,
  datasetState,
  filterLabel,
  gradeLetters,
  hasFilters,
  keyLabel,
  linkTarget,
  matchingView,
  parseReferenceState,
  parseSavedViews,
  pageRange,
  referenceParams,
  rowCells,
  rowQuery,
  rowStatus,
  savedFilters,
  SORT_FIELDS,
  withSavedView,
  type ReferenceState,
} from "@/portals/admin/screens/reference/referenceModel"
import { COVERAGE_STATES, DATASETS } from "@/lib/adminReference"

const parse = (search: string) => parseReferenceState(new URLSearchParams(search))
const DEFAULT: ReferenceState = {
  dataset: "grade_boundaries",
  view: "rows",
  subject: null,
  session: null,
  status: null,
  source: null,
  q: "",
  sort: null,
  dir: "asc",
  page: 1,
}

function row(over: Partial<ReferenceRow> = {}): ReferenceRow {
  return {
    keyId: "k1",
    key: {},
    row: {},
    rowSha256: "0".repeat(64),
    owner: null,
    lockedReason: null,
    draft: null,
    updatedAt: null,
    ...over,
  }
}

describe("the URL holds the screen's state", () => {
  it("is empty for the defaults", () => {
    expect(parse("")).toEqual(DEFAULT)
    expect(referenceParams(DEFAULT).toString()).toBe("")
  })

  const FULL: ReferenceState = {
    dataset: "exam_dates",
    view: "coverage",
    subject: "0580",
    session: "s24",
    status: "draft",
    source: "admin",
    q: "22 & more",
    sort: "examDate",
    dir: "desc",
    page: 3,
  }

  it("round-trips every field", () => {
    expect(parseReferenceState(referenceParams(FULL))).toEqual(FULL)
  })

  it("round-trips the anomalies view", () => {
    const state = { ...DEFAULT, view: "anomalies" as const }
    expect(referenceParams(state).get("view")).toBe("anomalies")
    expect(parseReferenceState(referenceParams(state))).toEqual(state)
  })

  it.each(DATASETS)("round-trips each sort field of %s", (dataset) => {
    expect(SORT_FIELDS[dataset].length).toBeGreaterThan(0)
    for (const { field } of SORT_FIELDS[dataset]) {
      const state = { ...DEFAULT, dataset, sort: field, dir: "desc" as const }
      expect(parseReferenceState(referenceParams(state))).toEqual(state)
    }
  })

  it.each([
    ["dataset=users", { dataset: "grade_boundaries" }],
    ["view=audit", { view: "rows" }],
    ["view=edit", { view: "rows" }],
    ["status=published", { status: null }],
    ["source=teacher", { source: null }],
    ["subject=../../x", { subject: null }],
    ["subject=" + "9".repeat(40), { subject: null }],
    ["session=s24%26status%3Ddraft", { session: null }],
    ["session=may_june-2024", { session: null }],
    ["session=S24", { session: null }],
    ["session=s2024", { session: null }],
    ["session=x24", { session: null }],
    ["session=specimen", { session: null }],
    ["sort=thresholds", { sort: null }],
    ["dataset=exam_dates&sort=maxMark", { sort: null }],
    ["sort=__proto__", { sort: null }],
    ["dir=sideways", { dir: "asc" }],
    ["sort=maxMark&dir=sideways", { dir: "asc" }],
    ["page=0", { page: 1 }],
    ["page=-4", { page: 1 }],
    ["page=2.5", { page: 1 }],
    ["page=1e3", { page: 1 }],
    ["page=999999999999", { page: 1 }],
    ["page=abc", { page: 1 }],
    ["q=" + "a".repeat(300), { q: "a".repeat(100) }],
    ["q=%20%20", { q: "" }],
  ])("falls back for %s", (search, expected) => {
    expect(parse(search)).toMatchObject(expected)
  })

  it("ignores a direction without a sort", () => {
    expect(parse("dir=desc").dir).toBe("asc")
  })

  it("keeps parameters it does not own out of the query", () => {
    expect(rowQuery(parse("evil=1&subject=0580"))).toEqual({
      subject: "0580",
      page: 1,
      pageSize: 50,
    })
  })

  it("sends every filter, and only what is set", () => {
    expect(rowQuery(FULL)).toEqual({
      subject: "0580",
      session: "s24",
      status: "draft",
      source: "admin",
      q: "22 & more",
      sort: "examDate",
      dir: "desc",
      page: 3,
      pageSize: 50,
    })
    expect(rowQuery({ ...DEFAULT, sort: "maxMark" })).toMatchObject({ sort: "maxMark", dir: "asc" })
  })

  it("keeps subject and session on another dataset, and drops what may not fit it", () => {
    expect(datasetState(FULL, "mark_schemes")).toEqual({
      ...DEFAULT,
      dataset: "mark_schemes",
      view: "coverage",
      subject: "0580",
      session: "s24",
    })
  })
})

// The final routes contract (client-contract-reference.md, 3 Dec).
const SORT_ALLOWLIST: Record<(typeof DATASETS)[number], readonly string[]> = {
  grade_boundaries: ["board", "kind", "maxMark", "maxMarkAfterWeighting", "optionCode", "paperNumber", "paperVariant", "parseIncomplete", "sessionMonth", "sessionYear", "sourceUrl", "subjectCode", "verified"],
  exam_dates: ["durationMinutes", "examDate", "paperNumber", "paperVariant", "sessionMonth", "sessionYear", "source", "startsAtLocal", "subjectCode", "zone"],
  catalogue: ["active", "board", "code", "durationMinutes", "kind", "name", "paperNumber", "parentCode", "practical", "qualificationLevel", "sourceDocument", "sourceUrl", "subjectCode", "syllabusVersion", "tier", "totalMarks"],
  mark_schemes: ["board", "maximumMark", "paperNumber", "paperVariant", "sessionMonth", "sessionYear", "sourceDocument", "subjectCode"],
  corpus_files: ["bytes", "contentType", "filename", "kind", "pages", "sha256", "sourceUrl"],
}

describe("the routes contract", () => {
  it.each(DATASETS)("sorts %s only by fields the server allows", (dataset) => {
    for (const { field } of SORT_FIELDS[dataset]) expect(SORT_ALLOWLIST[dataset]).toContain(field)
    for (const column of columnsFor(dataset, [])) if (column.sort) expect(SORT_ALLOWLIST[dataset]).toContain(column.sort)
  })

  it.each(["m24", "s24", "w26", "s99"])("sends the session %s as it is", (session) => {
    expect(rowQuery(parse(`session=${session}`)).session).toBe(session)
  })

  it("asks for coverage of every dataset but the catalogue", () => {
    expect(DATASETS.filter(hasCoverage)).toEqual(["grade_boundaries", "mark_schemes", "exam_dates", "corpus_files"])
    expect(hasCoverage("question_papers")).toBe(false)
  })

  it("never opens the catalogue on coverage, a subject or a session", () => {
    expect(parse("dataset=catalogue&view=coverage&subject=0580&session=s24&status=draft")).toMatchObject({ view: "rows", subject: null, session: null, status: "draft" })
    expect(datasetState({ ...DEFAULT, view: "coverage", subject: "0580", session: "s24" }, "catalogue")).toMatchObject({ view: "rows", subject: null, session: null })
    expect(datasetState({ ...DEFAULT, view: "history", subject: "0580" }, "catalogue")).toMatchObject({ view: "history", subject: null })
    expect(parse("dataset=corpus_files&view=coverage&session=s24")).toMatchObject({ view: "coverage", session: "s24" })
  })

  it("offers no mark scheme spreadsheet, which the server refuses", () => {
    expect(EXPORT_FORMATS.mark_schemes).toEqual(["json"])
    for (const dataset of DATASETS.filter((id) => id !== "mark_schemes")) expect(EXPORT_FORMATS[dataset]).toEqual(["csv", "json"])
  })

  it.each([
    [79.4, "79.4%"],
    [80, "80%"],
    [99.9, "99.9%"],
    [99.96, "99.9%"],
    [0, "0%"],
    [100, "100%"],
  ])("shows %s%% covered as %s, never more than it is", (pct, label) => {
    expect(coverageText(pct)).toBe(label)
  })
})

describe("saved views hold filters only", () => {
  const filtered: ReferenceState = { ...DEFAULT, subject: "0580", status: "draft", q: "alice", sort: "maxMark", page: 4 }

  it("takes the four filters and nothing else", () => {
    expect(savedFilters(filtered)).toEqual({ subject: "0580", session: null, status: "draft", source: null })
    expect(JSON.stringify(withSavedView([], filtered))).not.toContain("alice")
  })

  it("names a view after its filters", () => {
    expect(filterLabel(savedFilters({ ...DEFAULT, subject: "0580", session: "s24", status: "locked", source: "admin" }))).toBe(
      "0580 · s24 · Locked · Console",
    )
    expect(filterLabel(savedFilters(DEFAULT))).toBe("All rows")
  })

  it("saves a set of filters once, newest first, and at most twelve", () => {
    let views = withSavedView([], filtered)
    expect(withSavedView(views, { ...filtered, q: "bob" } as ReferenceState)).toHaveLength(1)
    for (let i = 0; i < 20; i += 1) views = withSavedView(views, { ...DEFAULT, subject: `05${10 + i}` })
    expect(views).toHaveLength(12)
    expect(views[0].subject).toBe("0529")
  })

  it("has nothing to save without a filter", () => {
    expect(hasFilters(savedFilters(DEFAULT))).toBe(false)
    expect(withSavedView([], DEFAULT)).toEqual([])
  })

  it("finds the saved view the filters match", () => {
    const views = withSavedView([], filtered)
    expect(matchingView(views, savedFilters(filtered))).toEqual(views[0])
    expect(matchingView(views, savedFilters(DEFAULT))).toBeNull()
  })

  it.each([
    null,
    "",
    "{",
    "{}",
    "42",
    '"x"',
    "[null, 3, [], {}]",
    '[{"subject":"<script>"}]',
    '[{"subject":{"code":"0580"}}]',
    '[{"status":"published"}]',
  ])("reads nothing from %j", (text) => {
    expect(parseSavedViews(text)).toEqual([])
  })

  it("drops any other property it finds", () => {
    expect(parseSavedViews('[{"subject":"0580","rows":[{"secret":1}],"q":"alice"}]')).toEqual([
      { subject: "0580", session: null, status: null, source: null },
    ])
  })
})

describe("rows read as their dataset", () => {
  const boundary = row({
    row: {
      kind: "component",
      subjectCode: "0580",
      sessionMonth: "may_june",
      sessionYear: 2024,
      paperNumber: 2,
      paperVariant: 2,
      maxMark: 70,
      thresholds: { B: 35, "A*": 57, A: 46 },
      verified: true,
      sourceUrl: "https://example.org/files/gt-s24.pdf?x=1",
    },
  })

  it("shows a component boundary", () => {
    const cells = rowCells("grade_boundaries", boundary, { "0580": "Mathematics" })
    expect(cells.title).toBe("0580/22")
    expect(cells.sub).toBe("s24 · Mathematics")
    expect(cells.values).toMatchObject({ maxMark: "70", "grade:A*": "57", "grade:A": "46", "grade:B": "35" })
    expect(cells.source).toEqual({ label: "gt-s24.pdf", href: "https://example.org/files/gt-s24.pdf?x=1" })
  })

  it("shows an option boundary", () => {
    const cells = rowCells(
      "grade_boundaries",
      row({
        row: {
          kind: "option",
          subjectCode: "0580",
          sessionMonth: "feb_mar",
          sessionYear: 2025,
          optionCode: "BX",
          componentNumbers: ["22", "42"],
          maxMarkAfterWeighting: 200,
          thresholds: { A: 150 },
          sourceUrl: null,
        },
      }),
      {},
    )
    expect(cells.title).toBe("0580 option BX")
    expect(cells.sub).toBe("m25 · Components 22, 42")
    expect(cells.values.maxMark).toBe("200")
    expect(cells.source).toEqual({ label: "None", href: null })
  })

  it("shows a mark scheme, an exam date, each catalogue kind and a file", () => {
    expect(
      rowCells(
        "mark_schemes",
        row({
          row: { subjectCode: "0606", sessionMonth: "oct_nov", sessionYear: null, paperNumber: 1, paperVariant: 3, maximumMark: 80, sourceDocument: "0606_w_ms_13.pdf" },
        }),
        {},
      ),
    ).toMatchObject({ title: "0606/13", sub: "w · No year", values: { maximumMark: "80" }, source: { label: "0606_w_ms_13.pdf", href: null } })
    expect(
      rowCells(
        "exam_dates",
        row({
          row: { subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2027, paperNumber: 2, paperVariant: "22", zone: "4", examDate: "2027-05-06", startsAtLocal: "09:00:00", durationMinutes: 90, source: "timetable.pdf" },
        }),
        {},
      ),
    ).toMatchObject({ title: "0580/22", sub: "s27", values: { zone: "4", examDate: "6 May 2027", startsAtLocal: "09:00", durationMinutes: "90 min" } })
    expect(rowCells("catalogue", row({ row: { kind: "subject", code: "0580", name: "Mathematics", active: false, qualificationLevel: "igcse", syllabusVersion: "2025-2027" } }), {})).toMatchObject({
      title: "0580",
      sub: "Mathematics",
      values: { kind: "Subject", detail: "Inactive · 2025-2027" },
    })
    expect(rowCells("catalogue", row({ row: { kind: "paper", subjectCode: "0580", paperNumber: 2, name: "Paper 2", tier: "extended", durationMinutes: 90, totalMarks: 70, practical: false } }), {})).toMatchObject({
      title: "0580 paper 2",
      sub: "Paper 2",
      values: { kind: "Paper", detail: "extended · 90 min · 70 marks" },
    })
    expect(rowCells("catalogue", row({ row: { kind: "topic", subjectCode: "0580", code: "C1.1", name: "Number", parentCode: null, strong: true, keywords: [] } }), {})).toMatchObject({
      title: "0580 C1.1",
      sub: "Number",
      values: { kind: "Topic" },
    })
    expect(
      rowCells(
        "corpus_files",
        row({ row: { sha256: "a".repeat(64), kind: "mark_scheme", paper: { subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 2, paperVariant: 2 }, filename: "0580_s24_ms_22.pdf", contentType: "application/pdf", bytes: 1_572_864, pages: 8 } }),
        {},
      ),
    ).toMatchObject({ title: "0580_s24_ms_22.pdf", sub: "0580/22 · s24", values: { kind: "Mark scheme", bytes: "1.5 MB", pages: "8" } })
  })

  it("survives a row with none of its fields", () => {
    for (const dataset of DATASETS) {
      const cells = rowCells(dataset, row(), {})
      expect(cells.title).not.toBe("")
      expect(JSON.stringify(cells)).not.toMatch(/undefined|NaN|\[object/)
    }
  })

  it.each(DATASETS)("gives %s a cell for each of its columns", (dataset) => {
    const columns = columnsFor(dataset, [boundary])
    const cells = rowCells(dataset, dataset === "grade_boundaries" ? boundary : row(), {})
    for (const column of columns) expect(cells.values, column.id).toHaveProperty([column.id])
  })

  it("orders the grades the rows carry, with no list of its own", () => {
    expect(gradeLetters([boundary, row({ row: { thresholds: { G: 4, E: 11 } } })])).toEqual(["A*", "A", "B", "E", "G"])
    expect(gradeLetters([row({ row: { thresholds: null } }), row({ row: { thresholds: ["A"] } })])).toEqual([])
  })

  it.each([
    ["javascript:alert(1)", null],
    ["data:text/html,x", null],
    ["http://example.org/a.pdf", "http://example.org/a.pdf"],
    ["https://example.org/a.pdf", "https://example.org/a.pdf"],
    ["https://a:b@example.org/a.pdf", null],
    ["/relative.pdf", null],
    ["not a url", null],
    [null, null],
    [7, null],
  ])("links %j only when it is a plain web address", (value, href) => {
    expect(linkTarget(value)).toBe(href)
  })
})

describe("each row's status is words", () => {
  const verified = { kind: "component", verified: true }
  it.each([
    [row({ row: verified }), "Verified", "ok"],
    [row({ row: { ...verified, verified: false } }), "Unverified", "warn"],
    [row({ row: { kind: "option", parseIncomplete: true } }), "Incomplete", "warn"],
    [row({}), "Live", "neutral"],
    [row({ draft: { id: "d", op: "upsert", revision: 1, payload: {}, baseSha256: null, stale: false } }), "Change drafted", "info"],
    [row({ draft: { id: "d", op: "delete", revision: 1, payload: null, baseSha256: null, stale: false } }), "Removal drafted", "info"],
    [row({ lockedReason: "teacher" }), "Locked", "neutral"],
    [row({ lockedReason: "teacher", draft: { id: "d", op: "upsert", revision: 1, payload: {}, baseSha256: null, stale: false } }), "Locked", "neutral"],
  ])("%#", (value, label, tone) => {
    expect(rowStatus(value)).toMatchObject({ label, tone })
  })

  it("says why a row is locked, and never shows a code it does not know", () => {
    expect(rowStatus(row({ lockedReason: "teacher" })).note).toBe("Added by a teacher")
    expect(rowStatus(row({ lockedReason: "no_unique_key" })).note).toBe("Missing the zone or year that identifies it")
    expect(rowStatus(row({ lockedReason: "something_new" })).note).toBeNull()
  })
})

describe("coverage", () => {
  it("gives every state its own words", () => {
    const labels = COVERAGE_STATES.map((state) => COVERAGE_LABEL[state])
    expect(labels.every((label) => label.length > 2)).toBe(true)
    expect(new Set(labels).size).toBe(COVERAGE_STATES.length)
  })

  it.each([
    [{ session: "s24", state: "loaded", have: 4, expected: 4 }, "4/4"],
    [{ session: "s24", state: "missing", have: 0, expected: 4 }, "0/4"],
    [{ session: "s24", state: "ready", have: 2, expected: 4 }, "2/4"],
    [{ session: "s24", state: "not_expected", have: 0, expected: 4 }, "–"],
    [{ session: "s24", state: "not_offered", have: 0, expected: 0 }, "–"],
  ] as const)("writes %j", (cell, text) => {
    expect(cellText(cell)).toBe(text)
  })

  it("counts the states of the subjects on show", () => {
    const coverage = {
      sessions: ["s24", "w24"],
      subjects: [
        { code: "0580", name: "Mathematics", cells: [{ session: "s24", state: "loaded" as const, have: 1, expected: 1 }, { session: "w24", state: "missing" as const, have: 0, expected: 1 }] },
        { code: "0606", name: "Additional", cells: [{ session: "s24", state: "ready" as const, have: 0, expected: 1 }, { session: "w24", state: "missing" as const, have: 0, expected: 1 }] },
      ],
    }
    expect(countStates(coverage.subjects)).toMatchObject({ loaded: 1, missing: 2, ready: 1 })
    expect(countStates([coverage.subjects[0]])).toMatchObject({ loaded: 1, missing: 1, ready: 0 })
  })
})

describe("history", () => {
  const change = (before: object | null, after: object | null): ChangeRow => ({
    dataset: "grade_boundaries",
    key: { subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2024, paperNumber: 2, paperVariant: 2 },
    before: before && { row: before as never, owner: null },
    after: after && { row: after as never, owner: null },
  })

  it("lists only the fields that differ, one level down", () => {
    expect(
      changedFields(change({ maxMark: 70, thresholds: { A: 46, B: 35 } }, { maxMark: 70, thresholds: { A: 47, B: 35 } })),
    ).toEqual([{ field: "thresholds A", before: "46", after: "47" }])
  })

  it("lists every field of an added or removed row", () => {
    expect(changedFields(change(null, { maxMark: 70 }))).toEqual([{ field: "max mark", before: null, after: "70" }])
    expect(changedFields(change({ maxMark: 70 }, null))).toEqual([{ field: "max mark", before: "70", after: null }])
  })

  it("tells an unset field from a null one, and cuts a long value", () => {
    expect(changedFields(change({ zone: null }, { zone: "4" }))).toEqual([{ field: "zone", before: "Empty", after: "4" }])
    const [field] = changedFields(change(null, { note: "x".repeat(500) }))
    expect(field.after!.length).toBeLessThanOrEqual(161)
  })

  it("cuts a long value around where it changed, so before and after never read the same", () => {
    const [field] = changedFields(change({ note: `${"x".repeat(160)}A${"y".repeat(300)}` }, { note: `${"x".repeat(160)}B${"y".repeat(300)}` }))
    expect(field.before).not.toBe(field.after)
    expect(field.before).toContain("xA")
    expect(field.after).toContain("xB")
    expect(field.before!.startsWith("…")).toBe(true)
    expect(Math.max(field.before!.length, field.after!.length)).toBeLessThanOrEqual(161)
  })

  it("names a row by its key", () => {
    expect(keyLabel(change(null, {}).key)).toBe("0580/22 · s24")
    expect(keyLabel({ sha256: "ab".repeat(32) })).toBe("File abababababab")
    expect(keyLabel({ kind: "subject", code: "0580" })).toBe("0580")
    expect(keyLabel({})).toBe("Row")
  })
})

describe("paging", () => {
  it.each([
    [1, 1315, { from: 1, to: 50, last: 27 }],
    [27, 1315, { from: 1301, to: 1315, last: 27 }],
    [1, 0, { from: 0, to: 0, last: 1 }],
    [9, 12, { from: 0, to: 0, last: 1 }],
  ])("page %i of %i", (page, total, expected) => {
    expect(pageRange(page, total)).toEqual(expected)
  })
})
