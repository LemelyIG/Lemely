// web/e2e/practice-run.spec.ts
import { test, expect, type Page } from "@playwright/test"
import { watchConsole } from "./console-errors"
import { injectSession, readSeed, type SeedAccount } from "./seed"

/*
 * L3 happy paths. The run: start screen, answer, check, reveal, leave sheet.
 * The check and answer-save endpoints are stubbed with page.route: CI never
 * makes a model call (the marker path is covered by pytest with a stubbed
 * correct_paper), and the seeded set is never changed, so every attempt,
 * a CI retry included, must meet the Start screen.
 * The result: a real marked set from the seed.
 */

async function asStudent(page: Page, account: SeedAccount) {
  await injectSession(page, { accessToken: account.accessToken, userId: account.userId, role: "student" })
}

test("practice run · start, answer, check, reveal, leave", async ({ page }) => {
  const seed = readSeed()
  const errors = watchConsole(page)
  const student = seed.practice.students.active
  await asStudent(page, student)

  // Order of the stubbed writes: the answer must be saved before Check sends anything (R4).
  const writes: string[] = []
  await page.route("**/api/student/practice/*/questions/*/check", async (route) => {
    if (route.request().method() !== "POST") return route.continue()
    writes.push("check")
    const ref = route.request().url().split("/questions/")[1].split("/")[0]
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        questionRef: decodeURIComponent(ref), status: "checked", awardedMarks: 1, maximumMarks: 1,
        points: [], correctOption: null, feedback: null, needsTeacherReview: false, error: null,
        combo: 1, bestCombo: 1, wonMarks: 1,
      }),
    })
  })

  await page.route("**/api/student/quizzes/*/answers/*", async (route) => {
    if (route.request().method() !== "PUT") return route.continue()
    const ref = route.request().url().split("/answers/")[1].split(/[/?]/)[0]
    const body = route.request().postDataJSON() as { answerText: string | null; workingText: string | null }
    if (body.answerText) writes.push("save")
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ questionRef: decodeURIComponent(ref), ...body, answeredAt: new Date().toISOString() }),
    })
  })

  await page.goto(`/student/practice/set/${student.unsubmittedAssignmentId}`)

  const start = page.getByRole("button", { name: "Start" })
  await expect(start).toBeVisible({ timeout: 15_000 })
  const answerHere = page.getByRole("radio", { name: /Answer here/ })
  await expect(answerHere).toHaveAttribute("aria-checked", "true")
  await answerHere.focus()
  await page.keyboard.press("ArrowRight")
  const print = page.getByRole("radio", { name: /Print and scan/ })
  await expect(print).toBeFocused()
  await expect(print).toHaveAttribute("aria-checked", "true")
  await page.keyboard.press("ArrowLeft")
  await start.click()

  const label = page.getByText(/^Question \d+ · \d+ marks?$/)
  await expect(label).toBeVisible({ timeout: 15_000 })
  const position = Number((await label.textContent())!.match(/^Question (\d+)/)![1])
  const choices = page.getByRole("radiogroup", { name: "Choose an answer" })
  if (await choices.isVisible().catch(() => false)) {
    await choices.getByRole("radio").first().click()
  } else {
    await page.getByLabel("Your final answer").fill("42")
  }
  await page.getByRole("button", { name: /^Check/ }).click()
  await expect(page.getByText("Spot on", { exact: true })).toBeVisible()
  expect(writes, "the answer is saved before Check, and Check ran once").toEqual([...writes.filter((w) => w === "save"), "check"])
  expect(writes.length).toBeGreaterThan(1)
  const next = page.getByRole("button", { name: "Next question" })
  await next.focus()
  await page.keyboard.press("Enter")
  await expect(page.getByRole("group", { name: `Question ${position + 1}` })).toBeFocused()

  await page.getByRole("button", { name: "Leave for now" }).first().click()
  await expect(page.getByText("Leave for now?")).toBeVisible()
  await page.getByRole("button", { name: "Leave for now" }).last().click()
  await expect(page).toHaveURL(/\/student$/)

  expect(errors, JSON.stringify(errors, null, 2)).toEqual([])
})

test("practice run · resumes a set with a saved answer without showing Start", async ({ page }) => {
  const student = readSeed().practice.students.active
  await asStudent(page, student)
  await page.goto(`/student/practice/set/${student.resumedAssignmentId}`)
  await expect(page.getByRole("radio", { checked: true })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole("button", { name: "Start", exact: true })).toHaveCount(0)
})

test("practice result · a marked set shows the hero, answers and a next step", async ({ page }) => {
  const seed = readSeed()
  const errors = watchConsole(page)
  const student = seed.practice.students.active
  await asStudent(page, student)

  await page.goto(`/student/practice/result/${student.markedAssignmentId}`)
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(/You scored \d+ of \d+/)).toBeVisible()
  await expect(page.getByRole("list", { name: "Your answers" })).toBeVisible()
  await expect(page.getByRole("button", { name: /^(Next: |See your study plan)/ })).toBeVisible()

  expect(errors, JSON.stringify(errors, null, 2)).toEqual([])
})
