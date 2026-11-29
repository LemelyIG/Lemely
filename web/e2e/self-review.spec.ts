import { test, expect } from "@playwright/test"
import { watchConsole } from "./console-errors"
import { readSeed } from "./seed"

/*
 * Student self-review (spec 2026-09-17), end to end against the real
 * backend: the seeded `selfReview` student opens their one paper from
 * history (a refresh-safe route, not the live post-correction state),
 * self-marks the low-confidence question "2" as fully earned, and only then
 * sees the marker's verdict. The marks move 3/5 -> 5/5 because the marker
 * was unsure (D2); no judge and no Gemini key are involved.
 */

const ROW_2 = /^\+2 to win (2|Q2)/

test("a student self-marks a low-confidence question and the verdict is revealed only after", async ({
  page,
}) => {
  const seed = readSeed()
  const errors = watchConsole(page)
  const student = seed.students.selfReview

  await page.goto("/login")
  await page.getByLabel("Email").fill(student.email)
  await page.getByLabel("Password").fill(student.password)
  await page.getByRole("button", { name: /sign in/i }).click()
  await expect(page).toHaveURL(/\/student$/, { timeout: 15_000 })

  // This student's only paper is history index 0.
  await page.goto("/student/result/0")
  await expect(page.getByRole("status", { name: "Loading" })).toHaveCount(0, { timeout: 15_000 })

  // First view of this mark: the hold-to-reveal plays. Hold, release, and dock.
  const hold = page.getByRole("button", { name: "Hold to reveal your grade" })
  await expect(hold).toBeVisible({ timeout: 15_000 })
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
  await expect(page.getByLabel("3 out of 5 marks, 60 percent")).toBeVisible()

  // The row opens, then the self-mark entry point.
  await page.getByRole("button", { name: ROW_2 }).click()
  await page.getByRole("button", { name: "Mark it yourself" }).click()
  const form = page.getByTestId("self-review-form")
  await expect(form).toBeVisible()

  // Nothing about the marker's verdict is in the DOM before submission.
  await expect(page.getByTestId("self-review-outcome")).toHaveCount(0)
  await expect(page.getByText(/^Marker:/)).toHaveCount(0)
  // The three student-facing verdict strings (I6, task #63) use student
  // wording, deliberately distinct from the teacher screen's, and appear
  // only post-reveal. Nothing about them may leak into the DOM before the
  // student commits their own self-mark (the fields live on the revealed
  // shape only, `lemely/db/review_repo.py`'s `ReviewItemPoint`) -- this
  // assertion stays exactly this strict even though the post-reveal half
  // below now exercises the same three strings for real.
  await expect(
    page.getByText(
      /Marked correct|We did not see this step in your answer|The marker credited this, but we could not confirm your value/,
    ),
  ).toHaveCount(0)

  const submit = form.getByRole("button", { name: /submit and reveal/i })
  await expect(submit).toBeDisabled()

  // Three points, one radio group each. Choose "earned" on all three.
  const groups = form.getByRole("group")
  await expect(groups).toHaveCount(3)
  for (const index of [0, 1, 2]) {
    await groups.nth(index).getByLabel("I earned this").check()
  }
  await expect(submit).toBeEnabled()
  await submit.click()

  const outcome = page.getByTestId("self-review-outcome")
  await expect(outcome).toBeVisible({ timeout: 15_000 })
  await expect(
    outcome.getByText("Your self-mark moved this question from 1 to 3 out of 3."),
  ).toBeVisible()
  await expect(outcome.getByText("Your mark was applied")).toHaveCount(2)
  await expect(outcome.getByText("You and the marker agree")).toHaveCount(1)

  // The three I6 verdicts question "2" carries (p1 awarded, p2 withheld, p3
  // unverifiable -- `scripts/seed_e2e.py::self_review_report`) now render in
  // student wording, verbatim, only after this reveal -- the exact three
  // strings the pre-submit assertion above just proved absent.
  await expect(outcome.getByText("Marked correct")).toBeVisible()
  await expect(outcome.getByText("We did not see this step in your answer")).toBeVisible()
  await expect(
    outcome.getByText("The marker credited this, but we could not confirm your value"),
  ).toBeVisible()
  await expect(page.getByTestId("self-review-form")).toHaveCount(0)

  // One pass per question: a reload shows the revealed state, never the form.
  await page.reload()
  await expect(page.getByRole("status", { name: "Loading" })).toHaveCount(0, { timeout: 15_000 })
  await expect(page.getByLabel("5 out of 5 marks, 100 percent")).toBeVisible()
  await page.getByRole("button", { name: ROW_2 }).click()
  await expect(page.getByTestId("self-review-outcome")).toBeVisible()
  await expect(page.getByTestId("self-review-form")).toHaveCount(0)

  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})
