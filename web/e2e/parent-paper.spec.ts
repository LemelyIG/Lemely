import { test, expect, type Page } from "@playwright/test"
import type { QuestionResult, Result } from "@/lib/studentTypes"
import { watchConsole } from "./console-errors"
import { injectSession, readSeed } from "./seed"

/*
 * L11 · a parent opens one paper from the subject screen, read-only. The API is
 * stubbed through page.route (as parent-redesign.spec.ts does); only the parent
 * session is real.
 */

async function asParent(page: Page) {
  const seed = readSeed()
  await injectSession(page, { accessToken: seed.parent.accessToken, userId: seed.parent.userId, role: "parent" })
  return seed
}

const RESULT: Result = {
  code: "0625/32",
  paper: "Paper 3",
  session: "May/June 2026",
  markerLabel: "",
  headline: "30 out of 40.",
  summary: "",
  awarded: 30,
  max: 40,
  pct: 75,
  grade: "A",
  boundaryYear: "2025",
  railLeft: 70,
  railFoot: "30/40",
  railNote: "",
  theory: [],
  integrity: [],
  provenance: "",
  attemptId: "a1",
}

const QUESTIONS: QuestionResult[] = [
  { questionId: "1a", awardedMarks: 1, maxMarks: 3, markerSource: "ai", confidence: 0.5, topic: "Waves", plagiarismFlagged: false, questionResultId: "qr1" },
  { questionId: "1b", awardedMarks: 3, maxMarks: 3, markerSource: "ai", confidence: 0.99, topic: "Waves", plagiarismFlagged: false, questionResultId: "qr2" },
]

test("a parent opens a paper from the subject screen and sees no actions", async ({ page }) => {
  const errors = watchConsole(page)
  const seed = await asParent(page)
  const child = seed.students.declining
  const base = `**/api/parent/children/${child.userId}`
  await page.route(`${base}/papers/*`, (route) => route.fulfill({ json: RESULT }))
  await page.route(`${base}/attempts/a1/questions`, (route) => route.fulfill({ json: QUESTIONS }))
  await page.goto(`/parent/children/${child.userId}/subjects/0625`)
  await expect(page.getByRole("heading", { name: "Papers they’ve done" })).toBeVisible({ timeout: 15_000 })
  const link = page.getByRole("link", { name: /0625\// }).first()
  await expect(link).toHaveAttribute("href", new RegExp(`/parent/children/${child.userId}/papers/\\d+$`))
  const href = await link.getAttribute("href")
  await link.click()
  await expect(page).toHaveURL((url) => url.pathname === href)
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText("30 out of 40.")).toBeVisible()
  for (const name of [/delete/i, /share/i, /challenge/i, /retry|try again on this paper/i, /self.?review|mark myself/i]) {
    await expect(page.getByRole("button", { name })).toHaveCount(0)
  }
  await expect(page.getByText("Mark your own answer first")).toHaveCount(0)
  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})

test("a paper the API refuses shows the shared error panel", async ({ page }) => {
  const seed = await asParent(page)
  const child = seed.students.declining
  await page.route(`**/api/parent/children/${child.userId}/papers/0`, (route) =>
    route.fulfill({ status: 404, json: { detail: "Not found" } }),
  )
  await page.goto(`/parent/children/${child.userId}/papers/0`)
  await expect(page.getByText("We couldn’t load this paper")).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(/couldn.t find that/i)).toBeVisible()
})
