import { test, expect, type Page } from "@playwright/test"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import { watchConsole } from "./console-errors"
import { injectSession, readSeed } from "./seed"

/*
 * L11 · a parent opens one marked paper from the subject screen, read-only. The paper is the
 * canonical `/api/attempts/{attemptId}/result` (the one result the student root also reads); the
 * page asks the server for the parent's view of it. The result API is stubbed through page.route
 * (as parent-redesign.spec.ts does); the parent session and the subject screen are real.
 */

async function asParent(page: Page) {
  const seed = readSeed()
  await injectSession(page, { accessToken: seed.parent.accessToken, userId: seed.parent.userId, role: "parent" })
  return seed
}

/** A lost-mark row exactly as the server sends it to a parent: nothing to act on. */
const QUESTION: ResultQuestion = {
  questionResultId: "qr1",
  questionId: "1a",
  topic: "Waves",
  awardedMarks: 1,
  maxMarks: 3,
  lostMarks: 2,
  confidence: 0.5,
  feedback: null,
  schemeText: null,
  hasCrop: false,
  markerScored: true,
  pendingTeacher: false,
  selfReviewable: false,
  challenge: null,
  // A hostile payload on purpose: the screen must stay read-only even if the server slipped.
  canChallenge: true,
  challengeBlock: null,
  confirmChallenge: false,
  minReasonChars: 20,
  needsSchemeTick: false,
}

function resultFor(attemptId: string): PaperResult {
  return {
    attemptId,
    viewer: "parent",
    subjectCode: "0625",
    subjectName: "Physics",
    paperNumber: 3,
    paperVariant: 2,
    sessionLabel: "May/June 2026",
    awardedMarks: 30,
    maxMarks: 40,
    percentage: 75,
    grade: "A",
    gradeNote: null,
    boundaryEstimated: false,
    nextGrade: "A*",
    marksToNextGrade: 5,
    deltaVsLast: null,
    isFirstPaper: false,
    recordedAt: "2026-06-01T10:00:00Z",
    questions: [QUESTION],
    challengeLimit: 3,
    challengesUsed: 0,
    reviewer: null,
  }
}

const ATTEMPT_ID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/

test("a parent opens a paper by its attempt id through the canonical result and can change nothing", async ({ page }) => {
  const errors = watchConsole(page)
  const seed = await asParent(page)
  const child = seed.students.declining
  const resultGets: string[] = []
  const removedRoutes: string[] = []
  const writes: string[] = []
  page.on("request", (request) => {
    const url = new URL(request.url())
    if (!url.pathname.startsWith("/api/")) return
    if (/^\/api\/parent\/children\/[^/]+\/(papers|attempts)\//.test(url.pathname)) removedRoutes.push(url.pathname)
    // The shell syncs the browser's timezone on every load; it is not the paper's doing.
    if (request.method() !== "GET" && url.pathname !== "/api/me/timezone") writes.push(`${request.method()} ${url.pathname}`)
  })
  await page.route("**/api/attempts/*/result", (route) => {
    const attemptId = new URL(route.request().url()).pathname.split("/")[3]
    resultGets.push(attemptId)
    return route.fulfill({ json: resultFor(attemptId) })
  })

  await page.goto(`/parent/children/${child.userId}/subjects/0625`)
  await expect(page.getByRole("heading", { name: "Papers they’ve done" })).toBeVisible({ timeout: 15_000 })
  const link = page.getByRole("link", { name: /0625\// }).first()
  await expect(link).toHaveAttribute("href", new RegExp(`^/parent/children/${child.userId}/papers/${ATTEMPT_ID.source}$`))
  const href = (await link.getAttribute("href")) ?? ""
  const attemptId = href.split("/").pop() ?? ""
  await link.click()
  await expect(page).toHaveURL((url) => url.pathname === href)

  await expect(page.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Physics")
  await expect(page.getByText("Where the marks were lost")).toBeVisible()
  expect(resultGets, "the page reads the canonical result for the attempt id in the link").toContain(attemptId)

  // Open the lost-mark row, then look for anything a student could do from here.
  const row = page.locator("[data-row-toggle]").first()
  await row.click()
  await expect(row).toHaveAttribute("aria-expanded", "true")
  for (const name of [/delete/i, /share/i, /challenge/i, /retry|try again/i, /mark it yourself|self.?review/i, /^practise/i]) {
    await expect(page.getByRole("button", { name })).toHaveCount(0)
  }
  await expect(page.getByText("Mark your own answer first")).toHaveCount(0)

  expect(removedRoutes, "no parent paper or question route is called").toEqual([])
  expect(writes, "opening a paper writes nothing").toEqual([])
  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})

test("a paper the API refuses shows the unavailable panel and goes back to progress", async ({ page }) => {
  const seed = await asParent(page)
  const child = seed.students.declining
  await page.route("**/api/attempts/not-theirs/result", (route) =>
    route.fulfill({ status: 404, json: { code: "child_not_found", message: "Child not found." } }),
  )
  await page.goto(`/parent/children/${child.userId}/papers/not-theirs`)
  await expect(page.getByText("This paper isn't available")).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText("This child isn't linked to your account.")).toBeVisible()
  await page.getByRole("button", { name: "Back to progress" }).click()
  await expect(page).toHaveURL((url) => url.pathname === `/parent/children/${child.userId}`)
})
