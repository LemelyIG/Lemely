import { expect, type Page } from "@playwright/test"

/*
 * "Check your paper" → marking, for the golden fixture (0625, Paper 1, Variant 2, May/June 2020).
 * The e2e server has no detection key, so the screen usually asks for the paper; when detection
 * does answer it confirms instead. Both branches wait on real UI state, never a one-shot check.
 */
export async function confirmFixturePaper(page: Page): Promise<void> {
  await expect(page.getByRole("heading", { name: "Check your paper" })).toBeVisible({ timeout: 30_000 })
  // Detection has settled once its placeholder is gone.
  await expect(page.getByText("Finding your paper…")).toHaveCount(0, { timeout: 30_000 })

  const confirm = page.getByRole("button", { name: "Yes, mark it" })
  if ((await confirm.count()) === 0) {
    await page.getByRole("button", { name: "Choose paper" }).click()
    const sheet = page.getByRole("dialog")
    const choose = async (select: RegExp, option: RegExp) => {
      await sheet.getByRole("button", { name: select }).click()
      await page.getByRole("option", { name: option }).click()
    }
    await expect(sheet.getByRole("heading", { name: "Choose your subject" })).toBeVisible()
    await choose(/^Subject/, /0625/)
    await sheet.getByRole("button", { name: "Continue" }).click()
    await expect(sheet.getByRole("heading", { name: "Choose your paper" })).toBeVisible()
    await choose(/^Paper/, /Paper 1$/)
    await sheet.getByRole("button", { name: "Continue" }).click()
    await expect(sheet.getByRole("heading", { name: "Choose your variant" })).toBeVisible()
    await choose(/^Variant/, /Variant 2/)
    await sheet.getByRole("button", { name: "Continue" }).click()
    await expect(sheet.getByRole("heading", { name: "Choose your session" })).toBeVisible()
    await choose(/^Session/, /May\/June/)
    await sheet.getByLabel("Year").fill("2020")
    await sheet.getByRole("button", { name: "Continue" }).click()
    await expect(sheet.getByRole("heading", { name: "Check your choices" })).toBeVisible()
    await sheet.getByRole("button", { name: "Use this paper" }).click()
    await expect(sheet).toHaveCount(0)
  }
  await expect(confirm).toBeEnabled({ timeout: 30_000 })
  await confirm.click()
}
