import { readFile } from "node:fs/promises"
import { expect, test } from "@playwright/test"
import type { Locator, Page } from "@playwright/test"
import { watchConsole } from "./console-errors"
import { injectSession, readSeed } from "./seed"

/*
 * L8 happy paths for the teacher papers screens, on the seeded teacher and class (scripts/seed_e2e.py):
 * the class's exams, one exam's summary, its marks download, and a student opened from that exam.
 *
 * What the seed makes of them. The class roster is `declining`, `inactive` and `control`, all in subject 0625.
 * `_persist_attempts` numbers each student's papers from 1, so `declining` sat papers 1 to 3 (82, 68, 55),
 * `control` papers 1 to 3 (55, 65, 78) and `inactive` paper 1 (75), every one May/June 2024 variant 1. That is
 * three exams, and Paper 1 (key 0625-11-mj-2024) has all three students. No exam reaches the five papers the
 * heatmap needs, so the exam is in its sparse state: the heatmap gate itself is covered by Vitest and pytest.
 *
 * The teacher is signed in with `injectSession`, like the other specs that are not about sign-in. The real
 * sign-in screen is walked by teacher-journey.spec.ts.
 */

const PAPER_ONE = "0625-11-mj-2024"

const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")

async function signInAsTeacher(page: Page) {
  const { teacher } = readSeed()
  await injectSession(page, { accessToken: teacher.accessToken, userId: teacher.userId, role: "teacher" })
}

const classPapersPath = (classId: string) => `/teacher/classes/${classId}/papers`

/**
 * The exam title as the server writes it (`_title` in class_exams.py): the subject's name, then "Paper N". The
 * seeded class sits 0625, whose profile name is "Physics". Both the tile and the exam page's h1 carry it.
 */
const EXAM_TITLE = "Physics Paper 1"

/**
 * The Paper 1 tile among a class's exam tiles, found by its link: ExamTile is one anchor to
 * `/teacher/classes/:classId/papers/:examKey`. Matching the title text would not do, because the title is
 * "Physics Paper 1" and a text match on "Paper 1" alone never finds it.
 */
const paperOneTile = (page: Page) => page.locator(`main a[href$="/papers/${PAPER_ONE}"]`)

/** A student's row on the exam summary. The row's own button starts with the name; its Unshare button starts with "Unshare". */
const studentRow = (rows: Locator, name: string) =>
  rows.getByRole("button", { name: new RegExp(`^${escapeRegExp(name)}`) })

/** Clicks the download control and returns the file, checking it is named for this exam. */
async function saveMarks(page: Page) {
  const pending = page.waitForEvent("download")
  await page.getByRole("button", { name: "Download marks" }).click()
  const download = await pending
  expect(download.suggestedFilename()).toMatch(/ 0625-11 May-Jun 2024\.csv$/)
  return download
}

test("teacher opens a class's exams and one exam's summary", async ({ page }) => {
  const seed = readSeed()
  const { declining, inactive, control } = seed.students
  const errors = watchConsole(page)
  await signInAsTeacher(page)

  await page.goto(classPapersPath(seed.class.classId))
  const tiles = page.locator("main a").filter({ hasText: /Paper \d/ })
  await expect(tiles).toHaveCount(3, { timeout: 15_000 })
  await expect(page.getByText("3 students · 3 exams marked", { exact: true })).toBeVisible()

  const paperOne = paperOneTile(page)
  await expect(paperOne).toHaveCount(1)
  await expect(paperOne).toContainText(EXAM_TITLE)
  await expect(paperOne).toContainText("0625/11 · May/Jun 2024")
  await expect(paperOne).toContainText("average · 3 papers")
  await paperOne.click()

  await expect(page).toHaveURL(new RegExp(`${escapeRegExp(classPapersPath(seed.class.classId))}/${PAPER_ONE}$`))
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(EXAM_TITLE)
  await expect(page.getByText("0625/11 · May/Jun 2024 · 3 papers")).toBeVisible()
  await expect(page.locator("main").getByRole("link", { name: seed.class.name, exact: true })).toHaveAttribute(
    "href",
    classPapersPath(seed.class.classId),
  )

  // Sparse: the count of marked papers, a way to add more, a ghost spread, and a heatmap that says why it is off.
  await expect(page.getByText("3 of 3 papers marked", { exact: true })).toBeVisible()
  await expect(page.getByRole("button", { name: "Add papers" })).toBeVisible()
  await expect(page.getByRole("img", { name: "Grades will appear here" })).toBeVisible()
  await expect(page.getByRole("radio", { name: "Summary" })).toBeChecked()
  await expect(page.getByRole("radio", { name: "Heatmap" })).toBeDisabled()
  await expect(page.getByText("Heatmap shows once 5 papers are marked")).toBeVisible()

  await expect(page.getByRole("heading", { name: "Marked so far" })).toBeVisible()
  const rows = page.getByRole("list", { name: "Students" })
  await expect(rows.getByRole("listitem")).toHaveCount(3)
  for (const student of [declining, inactive, control]) {
    await expect(studentRow(rows, student.displayName)).toBeVisible()
  }

  expect(errors).toEqual([])
})

test("teacher downloads one exam's marks as a CSV", async ({ page }) => {
  const seed = readSeed()
  const { declining, inactive, control } = seed.students
  const errors = watchConsole(page)
  await signInAsTeacher(page)

  await page.goto(`${classPapersPath(seed.class.classId)}/${PAPER_ONE}`)
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(EXAM_TITLE, { timeout: 15_000 })

  const download = await saveMarks(page)
  const csv = await readFile(await download.path(), "utf8")
  const lines = csv.trim().split("\n")
  // A header and one row per student, in the server's column order.
  expect(lines).toHaveLength(4)
  expect(lines[0]).toMatch(/^Student,.*Total,Out of,Percentage,Grade,Shared with class$/)
  for (const student of [declining, inactive, control]) {
    expect(csv).toContain(student.displayName)
  }
  // `declining`'s Paper 1: 82 of 100, 82 percent, shared. Question columns, if the seed has any, sit before the total.
  expect(csv).toMatch(new RegExp(`^${escapeRegExp(declining.displayName)},(?:.*,)?82,100,82,[^,]+,yes$`, "m"))

  expect(errors).toEqual([])
})

test.describe("student detail", () => {
  // Wide enough for the two-column layout (xl), whatever the project's default viewport is.
  test.use({ viewport: { width: 1440, height: 900 } })

  test("teacher opens a student from an exam in two columns", async ({ page }) => {
    const seed = readSeed()
    const { declining } = seed.students
    const errors = watchConsole(page)
    await signInAsTeacher(page)

    await page.goto(`${classPapersPath(seed.class.classId)}/${PAPER_ONE}`)
    const rows = page.getByRole("list", { name: "Students" })
    await studentRow(rows, declining.displayName).click({ timeout: 15_000 })

    await expect(page).toHaveURL(new RegExp(`/teacher/students/${declining.userId}$`))
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(declining.displayName, { timeout: 15_000 })
    // The history Back control is the phone's way out; from md up the sidebar and breadcrumb are. It stays in the
    // page, hidden by CSS: the count keeps this from passing when the control is gone altogether.
    const back = page.getByRole("button", { name: "Back", exact: true, includeHidden: true })
    await expect(back).toHaveCount(1)
    await expect(back).toBeHidden()

    const risk = page.getByRole("region", { name: "At risk" })
    await expect(risk).toBeVisible()
    await expect(risk.getByText(/^At risk:/).first()).toBeVisible()

    // 82, 68, 55 in the order they were sat: the chart is named for its first and last.
    await expect(page.getByRole("img", { name: "Percentage per paper, from 82% to 55%" })).toBeVisible()

    const weakTopics = page.getByRole("heading", { name: "Weak topics" })
    const papers = page.getByRole("heading", { name: "Papers", exact: true })
    await expect(weakTopics).toBeVisible()
    await expect(papers).toBeVisible()
    const weakBox = await weakTopics.boundingBox()
    const papersBox = await papers.boundingBox()
    if (weakBox === null || papersBox === null) throw new Error("A column heading has no box on screen")
    // Two columns: the papers heading starts to the right of the weak topics column, on the same row.
    expect(papersBox.x).toBeGreaterThanOrEqual(weakBox.x + weakBox.width)
    expect(Math.abs(papersBox.y - weakBox.y)).toBeLessThan(2)

    const paperList = page.getByRole("list").filter({ hasText: "82/100" })
    await expect(paperList).toHaveCount(1)
    await expect(paperList.getByRole("listitem")).toHaveCount(3)
    await expect(paperList).toContainText("68/100")
    await expect(paperList).toContainText("55/100")

    expect(errors).toEqual([])
  })
})

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } })

  test("teacher reads an exam, saves its marks and comes back from a student", async ({ page }) => {
    const seed = readSeed()
    const { declining } = seed.students
    const errors = watchConsole(page)
    await signInAsTeacher(page)

    await page.goto(classPapersPath(seed.class.classId))
    const paperOne = paperOneTile(page)
    await expect(paperOne).toBeVisible({ timeout: 15_000 })
    await paperOne.click()

    const examPath = new RegExp(`${escapeRegExp(classPapersPath(seed.class.classId))}/${PAPER_ONE}$`)
    await expect(page).toHaveURL(examPath)
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(EXAM_TITLE)
    // The Summary and Heatmap switch is for md and up, and the phone's download is the icon button.
    // The switch is in the page and hidden by CSS: the count keeps this from passing when it is gone altogether.
    // getByRole leaves out display:none elements, so includeHidden is what finds the switch to count it.
    const heatmapSwitch = page.getByRole("radio", { name: "Heatmap", includeHidden: true })
    await expect(heatmapSwitch).toHaveCount(1)
    await expect(heatmapSwitch).toBeHidden()
    await expect(page.getByRole("button", { name: "Download marks" })).toBeVisible()
    await saveMarks(page)

    await studentRow(page.getByRole("list", { name: "Students" }), declining.displayName).click()
    await expect(page).toHaveURL(new RegExp(`/teacher/students/${declining.userId}$`))
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(declining.displayName)

    await page.getByRole("button", { name: "Back", exact: true }).click()
    await expect(page).toHaveURL(examPath)
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(EXAM_TITLE)

    expect(errors).toEqual([])
  })
})

test("teacher opens a student's paper in the review layout", async ({ page }) => {
  const seed = readSeed()
  await signInAsTeacher(page)
  await page.goto(`/teacher/students/${seed.students.declining.userId}`)
  await page.getByRole("link", { name: "Open" }).first().click()
  await expect(page).toHaveURL(/\/papers\/[0-9a-f-]{36}/)
  await expect(page.getByRole("radio", { name: "Marks lost" }).or(page.getByRole("button", { name: "Marks lost" }))).toBeVisible()
  await expect(page.getByRole("button", { name: "Next answer" })).toBeVisible()
})
