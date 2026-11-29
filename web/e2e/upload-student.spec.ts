import path from "node:path"
import { fileURLToPath } from "node:url"
import { expect, test, type APIRequestContext } from "@playwright/test"
import { screensDir } from "./report-dir"

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BACKEND_URL = "http://127.0.0.1:8000"
const SCAN_PATH = path.resolve(__dirname, "../../tests/golden/0625_m20_qp_12_mcq/scan.pdf")
const email = `e2e-upload-${Date.now()}@example.com`
const password = "CorrectHorseBattery9!"

test.beforeAll(async ({ playwright }) => {
  const request: APIRequestContext = await playwright.request.newContext()
  const res = await request.post(`${BACKEND_URL}/api/auth/signup`, { data: { email, password, role: "student" } })
  expect(res.ok(), await res.text()).toBeTruthy()
  await request.dispose()
})

test("student uploads a PDF on desktop, checks the paper and lands on the result", async ({ page }) => {
  await page.goto("/login")
  await page.getByLabel("Email").fill(email)
  await page.getByLabel("Password").fill(password)
  await page.getByRole("button", { name: /sign in/i }).click()
  await expect(page).toHaveURL(/\/student/, { timeout: 15_000 })

  await page.goto("/student/correct")
  // Desktop never gets a camera.
  await expect(page.getByRole("button", { name: /turn on camera|open camera|take photo/i })).toHaveCount(0)
  await expect(page.getByText("Drop your paper here")).toBeVisible()
  await page.locator('input[type="file"][multiple]').first().setInputFiles(SCAN_PATH)

  await expect(page.getByRole("heading", { name: "Check your paper" })).toBeVisible({ timeout: 30_000 })
  await page.screenshot({ path: path.join(screensDir(), "l6-check-paper.png"), fullPage: true })
  // The e2e server has no detection key: the screen asks for the paper, or confirms it.
  const confirm = page.getByRole("button", { name: "Yes, mark it" })
  if (await confirm.isVisible()) {
    await confirm.click()
  } else {
    await page.getByRole("button", { name: "Choose paper" }).click()
    await page.getByRole("button", { name: "Use this paper" }).click()
    await page.getByRole("button", { name: "Yes, mark it" }).click()
  }

  await expect(page).toHaveURL(/\/student\/result\//, { timeout: 60_000 })
  await expect(page.getByLabel("5 out of 8 marks, 63 percent")).toBeVisible()
})
