import { expect, test, type Browser, type Page } from "@playwright/test"

/*
 * The scan entry follows the device's primary pointer, never the window width. DB-free: every request
 * is a synthetic page.route fixture, so this runs with scan-entry.config.ts and none of the acceptance
 * suite's global setup. One case per device class: a touch phone (camera and plain file picker, no
 * drop target) and a desktop with a fine pointer (drop zone and file picker, never a camera).
 */
const session = (role: string) => ({ accessToken: "t", refreshToken: null, userId: "u1", role })
const profile = (role: string) => ({ id: "u1", role, displayName: "Sam", email: "sam@example.com", emailVerified: true })
const studentProfile = { profile: { qualificationLevel: null, gradeLevel: null, schoolName: null, hasExternalLessons: null, weeklyStudyHours: null, onboardingCompletedAt: "2026-01-01", examLocation: "Egypt", examZone: "eg", hiddenFromLeaderboards: false }, enrolments: [] }

type Device = "touch" | "desktop"
async function open(browser: Browser, device: Device, role: "student" | "teacher", path: string, gum?: string): Promise<Page> {
  const touch = device === "touch"
  const context = await browser.newContext({ viewport: touch ? { width: 390, height: 844 } : { width: 1280, height: 800 }, hasTouch: touch, isMobile: touch })
  const page = await context.newPage()
  await page.addInitScript(([s, name]) => {
    localStorage.setItem("lemely.session", JSON.stringify(s))
    if (name) Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: () => Promise.reject(Object.assign(new Error("x"), { name })) } })
  }, [session(role), gum ?? null] as const)
  await page.route("**/api/**", (route) => {
    const url = route.request().url()
    if (/\/api\/me\/profile/.test(url)) return route.fulfill({ json: profile(role) })
    if (/\/api\/me\/student-profile/.test(url)) return route.fulfill({ json: studentProfile })
    if (/\/api\/reference/.test(url)) return route.fulfill({ json: { subjects: [], qualificationLevels: [], examLocations: [] } })
    if (/\/api\/teacher\/classes/.test(url)) return route.fulfill({ json: { classes: [] } })
    if (/\/api\/teacher\/review/.test(url)) return route.fulfill({ json: { items: [], total: 0 } })
    if (/\/api\/papers\/recent|uploads\/recent/.test(url)) return route.fulfill({ json: { uploads: [] } })
    if (/\/api\/student\/uploads\/active/.test(url)) return route.fulfill({ status: 200, json: null })
    return route.fulfill({ status: 200, json: {} })
  })
  await page.goto(path)
  return page
}

test("touch phone: camera first, a plain file picker, no drop wording", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct")
  await expect(page.getByRole("button", { name: /turn on camera/i })).toBeVisible()
  await expect(page.getByText(/drop|drag/i)).toHaveCount(0)
  await page.getByRole("button", { name: /upload a file instead/i }).click()
  await expect(page.getByText(/drop|drag/i)).toHaveCount(0)
})

test("touch teacher with no camera: Choose a file opens the file picker in the same tap", async ({ browser }) => {
  const page = await open(browser, "touch", "teacher", "/teacher/upload", "NotFoundError")
  await page.getByRole("button", { name: /scan a paper/i }).click()
  const turnOn = page.getByRole("button", { name: /turn on camera/i })
  if (await turnOn.isVisible().catch(() => false)) await turnOn.click()
  await expect(page.getByRole("button", { name: /choose a file or photos/i })).toBeVisible()
  const chooser = page.waitForEvent("filechooser", { timeout: 5000 })
  await page.getByRole("button", { name: /choose a file or photos/i }).click()
  await chooser
})

test("desktop with a fine pointer: drop zone and file picker, never a camera", async ({ browser }) => {
  const page = await open(browser, "desktop", "student", "/student/correct")
  await expect(page.getByText(/drop/i).first()).toBeVisible()
  await expect(page.getByRole("button", { name: /turn on camera|scan/i })).toHaveCount(0)
})
