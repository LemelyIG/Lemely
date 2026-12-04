import { test, expect } from "@playwright/test"
import { watchConsole } from "./console-errors"

/*
 * L11 · `/email/unsubscribe?token=…`: after the one press the button is disabled and then replaced,
 * so focus must land on the heading that says what happened. The POST is stubbed through page.route;
 * the page is public, so there is no session.
 */

test("pressing Turn off leaves focus on the answer, and arriving does not take it", async ({ page }) => {
  const errors = watchConsole(page)
  let posts = 0
  await page.route("**/api/email/unsubscribe", (route) => {
    posts += 1
    return route.fulfill({ status: 204 })
  })
  await page.goto("/email/unsubscribe?token=abc.def")
  const heading = page.getByRole("heading", { level: 1, name: "Turn off these emails?" })
  await expect(heading).toBeVisible({ timeout: 15_000 })
  await expect(heading).not.toBeFocused()
  expect(posts, "arriving changes nothing").toBe(0)

  await page.getByRole("button", { name: "Turn off" }).click()
  const done = page.getByRole("heading", { level: 1, name: "Done" })
  await expect(done).toBeFocused()
  expect(posts).toBe(1)
  expect(errors, `console/page errors: ${JSON.stringify(errors, null, 2)}`).toEqual([])
})

test("a failed press puts focus on the failure, and Try again is next", async ({ page }) => {
  await page.route("**/api/email/unsubscribe", (route) => route.fulfill({ status: 500 }))
  await page.goto("/email/unsubscribe?token=abc.def")
  await page.getByRole("button", { name: "Turn off" }).click()
  await expect(page.getByRole("heading", { level: 1, name: "That did not go through" })).toBeFocused()
  await page.keyboard.press("Tab")
  await expect(page.getByRole("button", { name: "Try again" })).toBeFocused()
})

test("a link without a token says so and takes no focus on arrival", async ({ page }) => {
  await page.goto("/email/unsubscribe")
  const heading = page.getByRole("heading", { level: 1, name: "This link does not work" })
  await expect(heading).toBeVisible({ timeout: 15_000 })
  await expect(heading).not.toBeFocused()
})
