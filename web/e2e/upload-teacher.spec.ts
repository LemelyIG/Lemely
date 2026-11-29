import { readFileSync } from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { expect, test, type APIRequestContext } from "@playwright/test"

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BACKEND_URL = "http://127.0.0.1:8000"
const SCAN_PATH = path.resolve(__dirname, "../../tests/golden/0625_m20_qp_12_mcq/scan.pdf")
const email = `e2e-teacher-upload-${Date.now()}@example.com`
const password = "CorrectHorseBattery9!"

test.beforeAll(async ({ playwright }) => {
  const request: APIRequestContext = await playwright.request.newContext()
  const res = await request.post(`${BACKEND_URL}/api/auth/signup`, { data: { email, password, role: "teacher" } })
  expect(res.ok(), await res.text()).toBeTruthy()
  await request.dispose()
})

test("teacher drops two files, one is skipped, the paper appears in recent uploads", async ({ page }) => {
  await page.goto("/login")
  await page.getByLabel("Email").fill(email)
  await page.getByLabel("Password").fill(password)
  await page.getByRole("button", { name: /sign in/i }).click()
  await expect(page).toHaveURL(/\/teacher/, { timeout: 15_000 })

  await page.goto("/teacher/upload")
  await expect(page.getByRole("heading", { name: "Mark papers" })).toBeVisible()
  await page.locator('input[type="file"][multiple]').setInputFiles([
    { name: "scan.pdf", mimeType: "application/pdf", buffer: readFileSync(SCAN_PATH) },
    { name: "seating-plan.docx", mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer: Buffer.from("x") },
  ])
  await expect(page.getByText("1 file received")).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText("skipped · not a PDF or image")).toBeVisible()
  await expect(page.getByRole("heading", { name: "Recent uploads" })).toBeVisible()
  await expect(page.getByText("scan.pdf", { exact: false }).first()).toBeVisible({ timeout: 30_000 })
})
