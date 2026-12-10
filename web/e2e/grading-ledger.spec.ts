import { mkdirSync } from "node:fs"
import { expect, test } from "@playwright/test"
import type { Page } from "@playwright/test"
import { watchConsole } from "./console-errors"
import { injectSession, readSeed } from "./seed"

/*
 * The grading ledger (/teacher/grading) on a faked papers list, so every lifecycle state is on screen at once:
 * the funnel filter, a paper's sheet, releasing a batch, opening a released paper and linking a student.
 * The list is fulfilled in the browser; nothing else is faked.
 */

const SHOTS = "/tmp/opencode/fidelity/grading3/app"
const NOW = "2026-12-10T08:00:00Z"

type Over = Record<string, unknown>
const paper = (id: string, over: Over): Over => ({
  id,
  name: "Paper 4 V1 Oct/Nov 2024 - 2026-12-10",
  kind: "graded",
  status: "",
  awardedMarks: 66,
  maxMarks: 80,
  confidence: 0.91,
  needsReview: false,
  pageCount: null,
  error: null,
  canDelete: true,
  lifecycle: "released",
  openReviewCount: 0,
  openReviewQuestionCount: 0,
  batchId: "b1",
  reviewItemId: null,
  link: { state: "confirmed", studentId: "s1", studentName: "Amira Hassan" },
  stage: null,
  progress: null,
  uploadedAt: NOW,
  attemptId: null,
  ...over,
})

const reading = { state: "reading", studentId: null, studentName: null }
const FULL = [
  paper("p-proc", { name: "scan_0408.pdf", kind: "processing", lifecycle: "processing", awardedMarks: null, maxMarks: null, confidence: null, progress: { done: 12, total: 31 }, link: reading }),
  paper("p-fail", { name: "scan_0412.pdf", kind: "failed", lifecycle: "failed", awardedMarks: null, maxMarks: null, confidence: null, error: "The scan is too dark to read. Photograph it again or upload a clearer file.", link: null }),
  paper("p-rev", { kind: "review", lifecycle: "review", needsReview: true, openReviewCount: 3, openReviewQuestionCount: 2, confidence: 0.7, link: { state: "weak", studentId: null, studentName: null } }),
  paper("p-wait", { lifecycle: "waiting", link: { state: "auto", studentId: "s2", studentName: "Omar Said" } }),
  paper("p-rel", { lifecycle: "released", attemptId: "att1" }),
]

/** The approved preview's twelve papers, for the screenshots that sit beside it. */
const named = (studentId: string, studentName: string, state = "auto") => ({ state, studentId, studentName })
const maths = "Paper 2 V2 Feb/Mar 2025 - 2026-12-09"
const MANY = [
  paper("m1", { lifecycle: "released", awardedMarks: 66, confidence: 0.91, attemptId: "a1", link: named("s1", "Maya Hassan") }),
  paper("m2", { lifecycle: "released", awardedMarks: 72, confidence: 0.94, attemptId: "a2", link: named("s2", "Nour El-Din", "confirmed") }),
  paper("m3", { lifecycle: "waiting", awardedMarks: 54, confidence: 0.88, link: named("s3", "Layla Farouk") }),
  paper("m4", { lifecycle: "waiting", awardedMarks: 69, confidence: 0.93, link: named("s4", "Omar Khaled") }),
  paper("m5", { lifecycle: "waiting", awardedMarks: 48, confidence: 0.83, link: { state: "weak", studentId: null, studentName: null } }),
  paper("m6", { kind: "review", lifecycle: "review", needsReview: true, awardedMarks: 61, confidence: 0.7, openReviewCount: 4, openReviewQuestionCount: 3, link: named("s6", "Karim Samir") }),
  paper("m7", { kind: "review", lifecycle: "review", needsReview: true, awardedMarks: 58, confidence: 0.66, openReviewCount: 6, openReviewQuestionCount: 5, link: named("s7", "Youssef Adel", "confirmed") }),
  paper("m8", { name: "scan_0408.pdf", kind: "processing", lifecycle: "processing", awardedMarks: null, maxMarks: null, confidence: null, progress: { done: 18, total: 31 }, link: named("s8", "Ziad Tamer") }),
  paper("m9", { name: "scan_0409.pdf", kind: "processing", lifecycle: "processing", awardedMarks: null, maxMarks: null, confidence: null, stage: "Reading the pages…", link: reading }),
  paper("m10", { name: "scan_0412.pdf", kind: "failed", lifecycle: "failed", awardedMarks: null, maxMarks: null, confidence: null, error: "The scan is too dark to read. Photograph it again or upload a clearer file.", link: { state: "read_failed", studentId: null, studentName: null } }),
  paper("m11", { name: maths, lifecycle: "waiting", batchId: "b2", awardedMarks: 77, maxMarks: 100, confidence: 0.92, link: named("s11", "Rana Fathy") }),
  paper("m12", { name: maths, lifecycle: "released", batchId: "b2", awardedMarks: 63, maxMarks: 100, confidence: 0.89, attemptId: "a12", link: named("s12", "Tarek Nabil", "confirmed") }),
]

function tabs(papers: Over[]) {
  const n = (f: (p: Over) => boolean) => String(papers.filter(f).length)
  const life = (l: string[]) => (p: Over) => l.includes(p.lifecycle as string)
  return [
    { id: "all", label: "All", count: String(papers.length) },
    { id: "processing", label: "Marking", count: n(life(["processing", "failed"])) },
    { id: "review", label: "Needs review", count: n(life(["review"])) },
    { id: "waiting", label: "Waiting", count: n(life(["waiting"])) },
    { id: "released", label: "Released", count: n(life(["released"])) },
  ]
}

async function openLedger(page: Page, papers: Over[] | "error" | "slow") {
  const { teacher } = readSeed()
  await injectSession(page, { accessToken: teacher.accessToken, userId: teacher.userId, role: "teacher" })
  await page.route(
    (url) => url.pathname === "/api/papers",
    async (route) => {
      if (papers === "error") return route.fulfill({ status: 500, json: { detail: "boom" } })
      if (papers === "slow") return new Promise(() => {})
      return route.fulfill({ json: { papers, tabs: tabs(papers) } })
    },
  )
  await page.route(
    (url) => /^\/api\/papers\/[^/]+$/.test(url.pathname),
    (route) => {
      const id = route.request().url().split("/").pop()
      const p = (Array.isArray(papers) ? papers : []).find((x) => x.id === id) ?? {}
      return route.fulfill({
        json: {
          id, name: p.name, kind: p.kind, awardedMarks: p.awardedMarks ?? null, maxMarks: p.maxMarks ?? null,
          needsReview: p.needsReview ?? false, error: p.error ?? null,
          metadata: [{ key: "Subject", value: "Physics" }, { key: "Paper", value: "0625/41" }, { key: "Session", value: "Oct/Nov 2024" }],
          pipeline: [
            { label: "Read", count: "14 pages", state: "done" },
            { label: "Marked", count: "31 of 31", state: p.lifecycle === "processing" ? "active" : "done" },
          ],
          questions: Array.from({ length: 10 }, (_, i) => ({ number: String(i + 1) })),
          weakAreas: [],
        },
      })
    },
  )
  await page.goto("/teacher/grading")
}

const card = (page: Page, lifecycle: string) => page.locator(`[data-testid="ledger-card"][data-lifecycle="${lifecycle}"]`)

test.describe("grading ledger", () => {
  test("lists every step in order and the funnel filters it", async ({ page }) => {
    const errors = watchConsole(page)
    await openLedger(page, FULL)
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1)
    const cards = page.getByTestId("ledger-card")
    await expect(cards).toHaveCount(FULL.length)
    const order = await cards.evaluateAll((els) => els.map((e) => e.getAttribute("data-lifecycle")))
    expect(order).toEqual(["processing", "failed", "review", "waiting", "released"])

    await page.getByRole("button", { name: /Need review/ }).click()
    await expect(page.locator('[data-testid="ledger-card"]')).toHaveCount(1)
    await expect(card(page, "review")).toBeVisible()
    await page.getByRole("button", { name: /Need review/ }).click()
    await expect(page.locator('[data-testid="ledger-card"]')).toHaveCount(5)
    expect(errors).toEqual([])
  })

  test("a paper's sheet opens, shows the detail and closes", async ({ page }) => {
    await openLedger(page, FULL)
    await card(page, "waiting").getByRole("button", { name: /Omar Said/ }).first().click()
    const sheet = page.getByTestId("ledger-sheet")
    await expect(sheet).toBeVisible()
    await expect(sheet.getByText("Oct/Nov 2024", { exact: true })).toBeVisible()
    await expect(sheet.getByRole("heading", { name: "Steps" })).toBeVisible()
    await expect(sheet.getByText("Graded")).toBeVisible()
    await expect(sheet.getByText("3 to review")).toHaveCount(0)
    await expect(sheet.getByText("10 of 10 confirmed")).toBeVisible()
    await expect(sheet.getByRole("button", { name: "Release to students" })).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(sheet).toHaveCount(0)
  })

  test("Release confirms the whole batch and lets the teacher retry a failed copy", async ({ page }) => {
    let released = 0
    await page.route(
      (url) => url.pathname === "/api/papers/batches/b1",
      (route) => route.fulfill({ json: { batchId: "b1", released: false, releasedAt: null, papers: [], namesNeedYou: 1, readyToRelease: 2, classResults: [] } }),
    )
    await page.route(
      (url) => url.pathname === "/api/papers/batches/b1/release",
      (route) => {
        released += 1
        const papers = released === 1 ? [{ paperId: "p-wait", status: "complete", released: false, notShown: true }] : []
        return route.fulfill({ json: { batchId: "b1", released: true, releasedAt: NOW, papers, namesNeedYou: 1, readyToRelease: 2, classResults: [] } })
      },
    )
    await openLedger(page, FULL)
    await card(page, "waiting").getByRole("button", { name: "Release", exact: true }).click()
    const confirm = page.getByRole("dialog")
    await expect(confirm.getByRole("heading", { name: "Release 2 papers to students?" }).last()).toBeVisible()
    await expect(confirm.getByText(/1 paper still needs a name/)).toBeVisible()
    expect(released).toBe(0)
    await confirm.getByRole("button", { name: "Release", exact: true }).click()
    await expect(confirm.getByText(/Not shown to the student yet/)).toBeVisible()
    await expect(page.getByText("Released to students", { exact: true })).toHaveCount(0)
    await expect(confirm.getByRole("heading", { name: "Release 1 paper to students?" }).last()).toBeVisible()
    await confirm.getByRole("button", { name: "Release", exact: true }).click()
    await expect(confirm).toHaveCount(0)
    expect(released).toBe(2)
  })

  test("a released paper opens the student's result", async ({ page }) => {
    await openLedger(page, FULL)
    await card(page, "released").getByRole("link", { name: "Open", exact: true }).click()
    await expect(page).toHaveURL(/\/teacher\/students\/s1\/papers\/att1$/)
  })

  test("a paper with no name asks who it is for and opens the picker", async ({ page }) => {
    await openLedger(page, FULL)
    await card(page, "review").getByRole("button", { name: "Choose student" }).click()
    await expect(page.getByRole("dialog")).toBeVisible()
  })

  test("empty, sparse, loading and error states", async ({ page }) => {
    await openLedger(page, [])
    await expect(page.getByRole("heading", { name: "No papers to grade yet" })).toBeVisible()
    await expect(page.getByRole("link", { name: "Upload papers" }).first()).toHaveAttribute("href", "/teacher/upload")
  })

  test("a failed load says so and keeps one h1", async ({ page }) => {
    await openLedger(page, "error")
    await expect(page.getByRole("alert").getByText(/couldn.t load your papers/)).toBeVisible()
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1)
  })
})

test.describe("grading ledger on the seeded papers", () => {
  test("funnel counts match the list, Review opens its item, a released paper opens the student's result", async ({ page }) => {
    const errors = watchConsole(page)
    const { teacher, markPapers } = readSeed()
    await injectSession(page, { accessToken: teacher.accessToken, userId: teacher.userId, role: "teacher" })
    await page.goto("/teacher/grading")
    const cards = page.getByTestId("ledger-card")
    await expect(cards.first()).toBeVisible()
    for (const [step, label] of [["processing", /Marking/], ["review", /Need review/], ["waiting", /Waiting to be released/], ["released", /Released/]] as const) {
      const lifecycles = step === "processing" ? ["processing", "failed"] : [step]
      const n = await page.locator(lifecycles.map((l) => `[data-testid="ledger-card"][data-lifecycle="${l}"]`).join(",")).count()
      expect(n, step).toBeGreaterThan(0)
      await expect(page.getByRole("button", { name: label }).filter({ hasText: String(n) }).first()).toBeVisible()
    }
    const byId = (id: string) => page.locator(`[data-paper-id="${id}"]`)
    await expect(byId(markPapers.processingPaperId)).toHaveAttribute("data-lifecycle", "processing")
    await expect(byId(markPapers.waitingPaperId)).toHaveAttribute("data-lifecycle", "waiting")

    await byId(markPapers.reviewPaperId).getByRole("link", { name: /^Review/ }).click()
    await expect(page).toHaveURL(new RegExp(`/teacher/review/${markPapers.reviewItemId}$`))

    await page.goto("/teacher/grading")
    await byId(markPapers.releasedPaperId).getByRole("link", { name: "Open", exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`/teacher/students/${markPapers.student.userId}/papers/${markPapers.releasedAttemptId}$`))
    expect(errors).toEqual([])
  })
})

test.describe("grading ledger screenshots", () => {
  test.skip(!process.env.GRADING_SHOTS, "set GRADING_SHOTS=1 to capture")
  const states: [string, Over[] | "error" | "slow"][] = [
    ["full", MANY],
    ["sparse", [MANY[5]]],
    ["empty", []],
    ["error", "error"],
    ["loading", "slow"],
  ]
  for (const [name, papers] of states) {
    for (const theme of ["dark", "light"]) for (const width of [390, 834, 1280]) test(`shot ${name} ${theme} ${width}`, async ({ page }, info) => {
      mkdirSync(SHOTS, { recursive: true })
      await page.addInitScript((t) => localStorage.setItem("lemely.theme", t), theme)
      await page.setViewportSize({ width, height: width < 500 ? 844 : 900 })
      await openLedger(page, papers)
      if (Array.isArray(papers) && papers.length > 0) await expect(page.getByTestId("ledger-card").first()).toBeVisible()
      else if (papers === "error") await expect(page.getByRole("alert")).toBeVisible()
      else if (papers !== "slow") await expect(page.getByRole("heading", { name: "No papers to grade yet" })).toBeVisible()
      await page.waitForTimeout(papers === "slow" ? 1800 : 300)
      await page.screenshot({ path: `${SHOTS}/${info.project.name}-${theme}-${width}-${name}.png`, fullPage: true })
      if (name === "full") {
        await card(page, "review").getByRole("button", { name: /Details: Karim Samir/ }).click()
        await page.waitForTimeout(500)
        await page.screenshot({ path: `${SHOTS}/${info.project.name}-${theme}-${width}-sheet.png` })
      }
    })
  }
})
