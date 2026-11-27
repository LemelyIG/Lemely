import { test, expect, type Page } from "@playwright/test"
import type { NotificationPreferences, WeeklySummaryUpdate } from "@/lib/notificationPrefs"
import type { ChildWeaknesses } from "@/lib/parentTypes"
import { watchConsole } from "./console-errors"
import { injectSession, readSeed } from "./seed"

/*
 * L11 · parent subject, topics and Emails happy paths. The seeded child has
 * no weak areas, so the Topics list is served from a fixture through
 * page.route; the Emails test reads real preferences but mocks their updates.
 */

async function asParent(page: Page) {
  const seed = readSeed()
  await injectSession(page, { accessToken: seed.parent.accessToken, userId: seed.parent.userId, role: "parent" })
  return seed
}

test("subject shows the summary line, marks per paper and papers", async ({ page }) => {
  const errors = watchConsole(page)
  const seed = await asParent(page)
  const child = seed.students.declining
  await page.goto(`/parent/children/${child.userId}/subjects/0625`)
  // The h1 draws while the subject is still loading, so gate on a heading only the ready state renders.
  await expect(page.getByRole("heading", { name: "Papers they’ve done" })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible()
  await expect(page.getByText("Predicted")).toBeVisible()
  await expect(page.getByRole("heading", { name: "Marks per paper" })).toBeVisible()
  await expect(page.getByRole("group", { name: /^Paper \d:/ })).toBeVisible()
  await expect(page.getByRole("switch")).toHaveCount(0) // no settings on the dashboard
  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})

test("topics lists ranked rows, filters by subject and opens the topic sheet", async ({ page }) => {
  const errors = watchConsole(page)
  const seed = await asParent(page)
  const child = seed.students.declining
  const doing = { practisedThisWeek: 2, practiceAwarded: 7, practiceMaximum: 9, inPlanThisWeek: false, flashcardsDue: 0, assignment: null }
  await page.route(`**/api/parent/children/${child.userId}/weaknesses`, (route) =>
    route.fulfill({
      json: {
        childId: child.userId,
        displayName: child.displayName,
        paperCount: 3,
        weakTopics: [],
        topics: [
          { subjectCode: "0580", subjectName: "Mathematics", topic: "Vectors", lostMarks: 9, basisPapers: 3, trend: "worse",
            papers: [{ paperId: "0580/42", recordedAt: "2026-04-10T10:00:00Z", lostMarks: 4 }], doing },
          { subjectCode: "0625", subjectName: "Physics", topic: "Waves", lostMarks: 6, basisPapers: 3, trend: "same", papers: [],
            doing: { ...doing, practisedThisWeek: 0, practiceMaximum: 0, practiceAwarded: 0, inPlanThisWeek: true } },
        ],
      } satisfies ChildWeaknesses,
    }),
  )
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/parent/children/${child.userId}/topics`)
  await expect(page.getByRole("heading", { name: "Topics to work on" })).toBeVisible({ timeout: 15_000 })
  const list = page.getByRole("list", { name: "Topics to work on" })
  await expect(list.getByRole("listitem")).toHaveCount(2)

  await page.getByRole("tab", { name: "Physics" }).click()
  await expect(list.getByRole("listitem")).toHaveCount(1)
  await page.getByRole("tab", { name: "All" }).click()
  await expect(list.getByRole("listitem")).toHaveCount(2)

  await list.getByText("Vectors", { exact: true }).click()
  const sheet = page.getByRole("dialog", { name: "Vectors" })
  await expect(sheet.getByText(`What ${child.displayName} is doing`)).toBeVisible()
  await expect(sheet.getByText("Practised twice this week · 7 of 9 marks won back")).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(sheet).toBeHidden()
  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})

test("Emails flips one weekly summary with a one-item PUT", async ({ page }) => {
  const errors = watchConsole(page)
  const seed = await asParent(page)
  let preferences: NotificationPreferences | undefined
  await page.route("**/api/me/notification-preferences", async (route) => {
    if (route.request().method() === "GET") {
      if (!preferences) {
        const response = await route.fetch()
        if (!response.ok()) return route.fulfill({ response })
        preferences = (await response.json()) as NotificationPreferences
      }
      return route.fulfill({ json: preferences })
    }
    if (route.request().method() !== "PUT" || !preferences?.weeklySummaries) return route.abort()
    const body = route.request().postDataJSON() as { weeklySummaries: WeeklySummaryUpdate[] }
    preferences = {
      ...preferences,
      weeklySummaries: preferences.weeklySummaries.map((summary) => {
        const update = body.weeklySummaries.find(
          (item) => item.childId === summary.childId && item.subjectCode === summary.subjectCode,
        )
        return update ? { ...summary, enabled: update.enabled } : summary
      }),
    }
    return route.fulfill({ json: preferences })
  })
  await page.goto("/parent/emails")
  // The h1 draws while the preferences load, so gate on a heading only the loaded state renders.
  await expect(
    page.getByRole("heading", { name: `Weekly summary · ${seed.students.declining.displayName}` }),
  ).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole("heading", { level: 1, name: "Emails" })).toBeVisible()
  const firstWeekly = page.getByRole("switch").first()
  const before = (await firstWeekly.getAttribute("aria-checked")) ?? "false"
  const flipped = before === "true" ? "false" : "true"
  const isPut = (r: { url(): string; method(): string }) =>
    r.url().endsWith("/api/me/notification-preferences") && r.method() === "PUT"
  const put = page.waitForRequest(isPut)
  const saved = page.waitForResponse((r) => isPut(r.request()))
  await firstWeekly.click()
  const body = (await put).postDataJSON() as { weeklySummaries: WeeklySummaryUpdate[] }
  expect(Object.keys(body)).toEqual(["weeklySummaries"])
  expect(body.weeklySummaries).toHaveLength(1)
  expect(body.weeklySummaries[0].enabled).toBe(flipped === "true")
  expect((await saved).ok()).toBe(true)
  await expect(firstWeekly).not.toHaveAttribute("aria-busy", "true")
  await expect(firstWeekly).toHaveAttribute("aria-checked", flipped)
  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})

test("every child page head carries the child switcher, and switching keeps topics", async ({ page }) => {
  const errors = watchConsole(page)
  const seed = await asParent(page)
  const child = seed.students.declining
  const other = "99999999-9999-4999-8999-999999999999"
  const kid = (childId: string, displayName: string) => ({ childId, displayName, classes: [], statusLine: "", trend: null, lastActivityAt: null })
  await page.route("**/api/parent/children", (route) => route.fulfill({ json: { children: [kid(child.userId, child.displayName), kid(other, "Second Child")] } }))
  await page.setViewportSize({ width: 390, height: 844 })
  for (const tail of ["", "/subjects/0625", "/topics"]) {
    await page.goto(`/parent/children/${child.userId}${tail}`)
    // Exactly one: the head's (the shell hides its own copy on these routes), inside the page, not the bar.
    await expect(page.locator("main").getByRole("combobox", { name: /child/i })).toHaveCount(1, { timeout: 15_000 })
    await expect(page.getByRole("combobox", { name: /child/i })).toHaveCount(1)
  }
  await page.goto(`/parent/children/${child.userId}/topics`)
  await page.getByRole("combobox", { name: /child/i }).selectOption(other)
  await expect(page).toHaveURL(new RegExp(`/parent/children/${other}/topics$`))
  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})
