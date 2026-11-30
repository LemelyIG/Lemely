import { test, expect } from "@playwright/test"
import { watchConsole } from "./console-errors"
import { readSeed } from "./seed"

/*
 * Lane L7. The seeded `s1` student opens their one paper from history (index 0),
 * holds to reveal, sees the celebration, lands on the result, opens the confident
 * loss (Q3, 82%), confirms, writes a 40-character reason with the tick and sends.
 * The low-confidence loss (Q2) shows the scheme wording and no confirm step.
 */

const REASON = "I wrote g/cm3 on the line under my answer, see Q3."

test("a student reveals their result and challenges a confident mark", async ({ page }) => {
  const seed = readSeed()
  const errors = watchConsole(page)
  const student = seed.students.s1

  await page.goto("/login")
  await page.getByLabel("Email").fill(student.email)
  await page.getByLabel("Password").fill(student.password)
  await page.getByRole("button", { name: /sign in/i }).click()
  await expect(page).toHaveURL(/\/student$/, { timeout: 15_000 })

  await page.goto("/student/result/0")

  // Suspense: full-screen, no Binny, hold to reveal.
  const hold = page.getByRole("button", { name: "Hold to reveal your grade" })
  await expect(hold).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText("Hold to reveal")).toBeVisible()
  const box = await hold.boundingBox()
  if (!box) throw new Error("hold button has no box")
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await page.waitForTimeout(1100)
  await page.mouse.up()

  const go = page.getByRole("button", { name: "See my result" })
  await expect(go).toBeVisible({ timeout: 10_000 })
  await go.click()
  await expect(go).toHaveCount(0, { timeout: 5_000 })

  // The page.
  await expect(page.getByLabel("4 out of 9 marks, 44 percent")).toBeVisible()
  await expect(page.getByRole("img", { name: "Predicted grade D" })).toBeVisible()
  await expect(page.getByRole("heading", { name: "Marks you can win" })).toBeVisible()

  // Q2: low confidence, scheme wording, no confirm.
  await page.getByRole("button", { name: /^\+2 to win Q2/ }).click()
  await expect(page.getByText("Mark scheme")).toBeVisible()

  // Q3: confident, confirm, then the 40-character reason and the tick.
  await page.getByRole("button", { name: /^\+3 to win Q3/ }).click()
  await page.getByRole("button", { name: "Challenge this mark" }).click()
  await expect(page.getByText("Lemely was 82% sure on this one. You get 3 challenges per paper.")).toBeVisible()
  await page.getByRole("button", { name: "Yes, challenge" }).click()

  const send = page.getByRole("button", { name: "Send challenge" })
  await expect(send).toBeDisabled()
  await page.getByLabel("Justification").fill(REASON.slice(0, 39))
  await expect(page.getByText("39/40 min")).toBeVisible()
  await expect(send).toBeDisabled()
  await page.getByLabel("Justification").fill(REASON)
  await expect(send).toBeDisabled()
  await page.getByLabel("I have compared my answer with the mark scheme.").check()
  await expect(send).toBeEnabled()
  await send.click()

  await expect(page.getByText("Challenge sent", { exact: true })).toBeVisible({ timeout: 10_000 })

  // A reload does not replay the reveal (seen on this device).
  await page.reload()
  await expect(page.getByRole("heading", { name: "Marks you can win" })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole("button", { name: "Hold to reveal your grade" })).toHaveCount(0)

  expect(errors).toEqual([])
})
