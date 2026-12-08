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
const posts: string[] = []
async function open(browser: Browser, device: Device, role: "student" | "teacher", path: string, gum?: string): Promise<Page> {
  posts.length = 0
  const touch = device === "touch"
  const context = await browser.newContext({ viewport: touch ? { width: 390, height: 844 } : { width: 1280, height: 800 }, hasTouch: touch, isMobile: touch })
  const page = await context.newPage()
  await page.addInitScript(([s, name]) => {
    localStorage.setItem("lemely.session", JSON.stringify(s))
    if (name) Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: () => Promise.reject(Object.assign(new Error("x"), { name })) } })
  }, [session(role), gum ?? null] as const)
  await page.route("**/api/**", (route) => {
    const url = route.request().url()
    if (route.request().method() === "POST" && /\/api\/papers\/upload/.test(url)) {
      posts.push(url)
      return route.fulfill({ json: { paperId: "p1", uploadId: "u1", status: "queued" } })
    }
    if (route.request().method() === "POST" && /\/api\/student\/uploads\/[^/]+\/detect/.test(url)) {
      return route.fulfill({ json: { schemeSource: "bundled", paper: { code: "0625/42", subjectCode: "0625", subjectName: "Physics", paperNumber: 4, sessionMonth: "March", sessionYear: 2023, variant: 2, expectedPages: 3 } } })
    }
    if (route.request().method() === "POST" && /\/api\/student\/uploads(\?|$)/.test(url)) {
      posts.push(url)
      return route.fulfill({ json: { paperId: "p1", status: "queued" } })
    }
    if (/\/api\/me\/profile/.test(url)) return route.fulfill({ json: profile(role) })
    if (/\/api\/me\/student-profile/.test(url)) return route.fulfill({ json: studentProfile })
    if (/\/api\/reference/.test(url)) return route.fulfill({ json: { subjects: [], qualificationLevels: [], examLocations: [] } })
    if (/\/api\/teacher\/classes/.test(url)) return route.fulfill({ json: { classes: [{ id: "c1", label: "Class", studentCount: 0 }] } })
    if (/\/api\/teacher\/overview/.test(url)) return route.fulfill({ json: { paperCount: 1, pendingReviewCount: 0, atRisk: [], recentActivity: [] } })
    if (/\/api\/teacher\/review/.test(url)) return route.fulfill({ json: { items: [], total: 0 } })
    if (/\/api\/papers\/recent|uploads\/recent/.test(url)) return route.fulfill({ json: { uploads: [] } })
    if (/\/api\/student\/uploads\/active/.test(url)) return route.fulfill({ status: 200, json: null })
    return route.fulfill({ status: 200, json: {} })
  })
  await page.goto(path)
  // The scan screen is a lazy chunk: acting before it mounts lands on a screen that has not read its URL yet.
  if (path.startsWith("/student/correct") && !gum) {
    await page.getByText(/add your paper|drop your paper here/i).or(page.getByRole("button", { name: /turn on camera/i })).first().waitFor({ timeout: 30000 })
  }
  return page
}

test("touch phone: camera first, a plain file picker, no drop wording", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct")
  await expect(page.getByRole("button", { name: /turn on camera/i })).toBeVisible()
  await expect(page.getByText(/drop|drag/i)).toHaveCount(0)
  await page.getByRole("button", { name: /upload a file instead/i }).click()
  await expect(page.getByText(/drop|drag/i)).toHaveCount(0)
})

const PICKED = [
  { label: "a PDF", file: { name: "paper.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\n%%EOF") } },
  { label: "a photo", file: { name: "page.png", mimeType: "image/png", buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64") } },
]
for (const entry of PICKED) {
  for (const button of [/choose a file or photos/i]) {
    test(`touch teacher with no camera: choose a file with ${entry.label} lands as a row and a POST`, async ({ browser }) => {
      const page = await open(browser, "touch", "teacher", "/teacher/upload", "NotFoundError")
      await page.getByRole("button", { name: /scan a paper/i }).click()
      const turnOn = page.getByRole("button", { name: /turn on camera/i })
      if (await turnOn.isVisible().catch(() => false)) await turnOn.click()
      const choose = page.getByRole("button", { name: button }).first()
      await expect(choose).toBeVisible()
      const chooser = page.waitForEvent("filechooser", { timeout: 5000 })
      await choose.click()
      await (await chooser).setFiles(entry.file)
      await expect(page.getByText(entry.file.name).first()).toBeVisible({ timeout: 5000 })
      await expect.poll(() => posts.length, { timeout: 5000 }).toBe(1)
    })
  }
}

test("reselecting Scan from file mode returns to the camera without requesting permission", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct?source=file")
  await page.evaluate(() => { (window as any).__gum = 0; Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: () => { (window as any).__gum++; return Promise.reject(new Error("x")) } } }) })
  await page.getByRole("link", { name: /^scan a paper$/i }).click()
  await expect(page.getByRole("button", { name: /turn on camera/i })).toBeVisible()
  expect(await page.evaluate(() => (window as any).__gum)).toBe(0)
})

test("touch teacher never shows the drop veil", async ({ browser }) => {
  const page = await open(browser, "touch", "teacher", "/teacher")
  await expect(page.getByRole("heading", { name: "Mark papers" })).toBeVisible()
  await page.evaluate(() => { const t = new DataTransfer(); t.items.add(new File(["x"], "paper.pdf", { type: "application/pdf" })); window.dispatchEvent(new DragEvent("dragenter", { dataTransfer: t })); window.dispatchEvent(new DragEvent("drop", { dataTransfer: t, cancelable: true })) })
  await expect(page.getByText("Drop to start marking")).toHaveCount(0)
  expect(posts.length).toBe(0)
})

test("teacher drag veil clears when the primary pointer becomes touch", async ({ browser }) => {
  const page = await open(browser, "desktop", "teacher", "/teacher")
  await expect(page.getByRole("heading", { name: "Mark papers" })).toBeVisible()
  await expect(page.locator(".th-zone[data-over]")).toHaveCount(0) // idle: nothing is being dragged
  // A real file drag advertises the Files type.
  await page.evaluate(() => { const transfer = new DataTransfer(); transfer.items.add(new File(["x"], "paper.pdf", { type: "application/pdf" })); window.dispatchEvent(new DragEvent("dragenter", { dataTransfer: transfer })) })
  await expect(page.getByText("Drop to start marking")).toBeVisible()
  await expect(page.locator(".th-zone[data-over]")).toHaveCount(1)
  const cdp = await page.context().newCDPSession(page)
  await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 })
  await expect(page.getByText("Drop to start marking")).toHaveCount(0)
  await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: false })
  await expect(page.getByText("Drop to start marking")).toHaveCount(0)
})

// The first photo is still being encoded when the pointer flips to a fine one: the late page must not
// let Next upload twice, and Next must leave the review for the check.
test("a photo finishing after the pointer flips to fine uploads exactly once", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct")
  await page.context().grantPermissions(["camera"])
  await page.evaluate(() => {
    const real = HTMLCanvasElement.prototype.toBlob
    // The fake camera is a flat frame, which the blur check rejects: give the analysis sharp pixels.
    const realGet = CanvasRenderingContext2D.prototype.getImageData
    CanvasRenderingContext2D.prototype.getImageData = function (...a: [number, number, number, number]) {
      const d = realGet.apply(this, a)
      for (let i = 0; i < d.data.length; i += 4) { const v = (i / 4) % 2 ? 255 : 0; d.data[i] = d.data[i + 1] = d.data[i + 2] = v }
      return d
    }
    const held: (() => void)[] = []
    let open = false
    ;(window as unknown as { __release: () => void }).__release = () => { open = true; held.splice(0).forEach((f) => f()) }
    HTMLCanvasElement.prototype.toBlob = function (cb, type, q) { if (open) real.call(this, cb, type, q); else held.push(() => real.call(this, cb, type, q)) }
  })
  await page.getByRole("button", { name: /turn on camera/i }).click()
  const take = page.getByRole("button", { name: "Take photo" })
  await expect(take).toBeVisible({ timeout: 15000 })
  await page.waitForTimeout(2500) // let the frame analysis arm, so the page is judged on real pixels
  await take.click()
  const cdp = await page.context().newCDPSession(page)
  await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: false })
  await page.evaluate(() => (window as unknown as { __release: () => void }).__release())
  const next = page.getByRole("button", { name: /looks right/i })
  await expect(next).toBeVisible()
  await next.dblclick()
  await expect(next).toHaveCount(0)
  await page.waitForTimeout(500)
  expect(posts.length).toBe(1)
})

// Holds every canvas.toBlob until released, and counts what is held and what has been delivered, so a test can
// prove a shot is in flight before it leaves, and that the late callback really ran after it.
async function holdBlobs(page: Page): Promise<{ held: () => Promise<number>; delivered: () => Promise<number>; release: () => Promise<void> }> {
  await page.evaluate(() => {
    const real = HTMLCanvasElement.prototype.toBlob
    const held: (() => void)[] = []
    let open = false
    let delivered = 0
    const w = window as unknown as { __release: () => void; __held: () => number; __delivered: () => number }
    w.__release = () => { open = true; held.splice(0).forEach((f) => f()) }
    w.__held = () => held.length
    w.__delivered = () => delivered
    HTMLCanvasElement.prototype.toBlob = function (cb, type, q) {
      const done: BlobCallback = (b) => { delivered += 1; cb(b) }
      if (open) real.call(this, done, type, q)
      else held.push(() => real.call(this, done, type, q))
    }
  })
  return {
    held: () => page.evaluate(() => (window as unknown as { __held: () => number }).__held()),
    delivered: () => page.evaluate(() => (window as unknown as { __delivered: () => number }).__delivered()),
    release: () => page.evaluate(() => (window as unknown as { __release: () => void }).__release()),
  }
}

// Tracks the object URLs the page makes and revokes, so a test can prove a shot finishing after the screen is gone
// leaves none alive: nothing references them, so they would hold the photo in memory until the document unloads.
async function trackBlobUrls(page: Page): Promise<{ created: () => Promise<number>; live: () => Promise<number> }> {
  await page.evaluate(() => {
    const w = window as unknown as { __urlsCreated: number; __urlsLive: Set<string> }
    w.__urlsCreated = 0
    w.__urlsLive = new Set()
    const make = URL.createObjectURL.bind(URL)
    const revoke = URL.revokeObjectURL.bind(URL)
    URL.createObjectURL = (obj) => { const u = make(obj); w.__urlsCreated += 1; w.__urlsLive.add(u); return u }
    URL.revokeObjectURL = (u) => { w.__urlsLive.delete(u); revoke(u) }
  })
  return {
    created: () => page.evaluate(() => (window as unknown as { __urlsCreated: number }).__urlsCreated),
    live: () => page.evaluate(() => (window as unknown as { __urlsLive: Set<string> }).__urlsLive.size),
  }
}

// Release the held shot after the owner is gone: both encode stages must run (the late encode really finished),
// and every object URL it made must be revoked again.
async function releaseAndExpectNoUrlLeft(blobs: Awaited<ReturnType<typeof holdBlobs>>, urls: Awaited<ReturnType<typeof trackBlobUrls>>): Promise<void> {
  const before = { created: await urls.created(), live: await urls.live() }
  await blobs.release()
  await expect.poll(blobs.delivered).toBeGreaterThanOrEqual(2)
  expect(await urls.created()).toBeGreaterThan(before.created)
  expect(await urls.live()).toBe(before.live)
}

test("student: a photo in flight when Back leaves the screen leaves no image URL behind", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student")
  await page.context().grantPermissions(["camera"])
  const blobs = await holdBlobs(page)
  const urls = await trackBlobUrls(page)
  await page.getByRole("link", { name: /^scan a paper$/i }).click()
  await page.getByRole("button", { name: /turn on camera/i }).click()
  const take = page.getByRole("button", { name: "Take photo" })
  await expect(take).toBeVisible({ timeout: 15000 })
  await page.waitForTimeout(1500)
  await take.click()
  await expect.poll(blobs.held).toBe(1)
  await page.goBack() // another screen, not Close: the owner unmounts with the shot still encoding
  await expect(page).toHaveURL(/\/student$/)
  await expect(take).toHaveCount(0)
  await releaseAndExpectNoUrlLeft(blobs, urls)
})

test("teacher: a photo in flight when a link leaves Mark papers leaves no image URL behind", async ({ browser }) => {
  const page = await open(browser, "touch", "teacher", "/teacher/upload")
  await page.context().grantPermissions(["camera"])
  const blobs = await holdBlobs(page)
  const urls = await trackBlobUrls(page)
  await page.getByRole("button", { name: /scan a paper/i }).click()
  const turnOn = page.getByRole("button", { name: /turn on camera/i })
  if (await turnOn.isVisible().catch(() => false)) await turnOn.click()
  const take = page.getByRole("button", { name: "Take photo" })
  await expect(take).toBeVisible({ timeout: 15000 })
  await page.waitForTimeout(1500)
  await take.click()
  await expect.poll(blobs.held).toBe(1)
  // The camera covers the shell, so follow its Overview link from the page: a route change, not the camera's Close.
  await page.locator('a[href="/teacher"]').first().evaluate((a) => (a as HTMLElement).click())
  await expect(page).toHaveURL(/\/teacher$/)
  await expect(take).toHaveCount(0)
  await releaseAndExpectNoUrlLeft(blobs, urls)
})

test("a photo finishing after the camera was closed adds no page", async ({ browser }) => {
  const page = await open(browser, "touch", "teacher", "/teacher/upload")
  await page.context().grantPermissions(["camera"])
  const blobs = await holdBlobs(page)
  await page.getByRole("button", { name: /scan a paper/i }).click()
  const turnOn = page.getByRole("button", { name: /turn on camera/i })
  if (await turnOn.isVisible().catch(() => false)) await turnOn.click()
  const take = page.getByRole("button", { name: "Take photo" })
  await expect(take).toBeVisible({ timeout: 15000 })
  await page.waitForTimeout(1500)
  await take.click()
  await expect.poll(blobs.held).toBe(1) // the shot is in flight when Close is tapped
  await page.getByRole("button", { name: "Close" }).click()
  await expect(page.getByRole("heading", { name: "Mark papers" })).toBeVisible()
  await blobs.release()
  await expect.poll(blobs.delivered).toBeGreaterThanOrEqual(2) // the late encode really finished
  await page.waitForTimeout(500)
  await expect(page.getByText(/ready to send/i)).toHaveCount(0)
})

// The owner of the capture survives on the file route, so a shot that finishes after Close or Back lands in a live
// reducer: only the camera's own guard keeps it out. Hold the shot, prove it is in flight, leave, then release it.
for (const leave of ["Close", "Back"] as const) {
  test(`a photo in flight when ${leave} returns to Add your paper adds no page, and the next photo is kept`, async ({ browser }) => {
    const page = await open(browser, "touch", "student", "/student/correct?source=file")
    await page.context().grantPermissions(["camera"])
    const blobs = await holdBlobs(page)
    await page.getByRole("link", { name: /^scan a paper$/i }).click()
    await page.getByRole("button", { name: /turn on camera/i }).click()
    const take = page.getByRole("button", { name: "Take photo" })
    await expect(take).toBeVisible({ timeout: 15000 })
    await page.waitForTimeout(1500)
    await take.click()
    await expect.poll(blobs.held).toBe(1) // in flight, not yet delivered
    expect(await blobs.delivered()).toBe(0)
    if (leave === "Close") await page.getByRole("button", { name: "Close" }).click()
    else await page.goBack()
    await expect(page.getByText("Add your paper").first()).toBeVisible()
    await expect(take).toHaveCount(0)
    await expect(page).toHaveURL(/source=file/)
    await blobs.release()
    await expect.poll(blobs.delivered).toBeGreaterThanOrEqual(2) // both encode stages ran after leaving
    await page.waitForTimeout(500)
    await expect(page.getByRole("button", { name: /review pages/i })).toHaveCount(0)
    await expect(page.getByText(/ready to send/i)).toHaveCount(0)
    await expect(page.getByRole("button", { name: /^your pages, [1-9]/i })).toHaveCount(0)
    // Same owner, next camera: the counter outlives the camera, so a photo taken now must not be taken for the old one.
    await page.getByRole("link", { name: /^scan a paper$/i }).click()
    await page.getByRole("button", { name: /turn on camera/i }).click()
    await expect(take).toBeVisible({ timeout: 15000 })
    await page.waitForTimeout(1500)
    await take.click()
    // Auto capture may add more than one on the fake camera, so any count above zero is a kept photo.
    await expect(page.getByRole("button", { name: /^your pages, [1-9]/i })).toBeVisible({ timeout: 5000 })
  })
}

test("a fine pointer that becomes touch returns to the camera", async ({ browser }) => {
  const page = await open(browser, "desktop", "student", "/student/correct")
  await expect(page.getByText(/drop/i).first()).toBeVisible()
  const cdp = await page.context().newCDPSession(page)
  await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 })
  await expect(page.getByRole("button", { name: /turn on camera/i })).toBeVisible()
})

for (const outcome of ["cancel", "success"] as const) {
  test(`teacher picker from the camera screen keeps focus on the page after ${outcome}`, async ({ browser }) => {
    const page = await open(browser, "touch", "teacher", "/teacher/upload", "NotFoundError")
    await page.getByRole("button", { name: /scan a paper/i }).click()
    const turnOn = page.getByRole("button", { name: /turn on camera/i })
    if (await turnOn.isVisible().catch(() => false)) await turnOn.click()
    const chooser = page.waitForEvent("filechooser", { timeout: 5000 })
    await page.getByRole("button", { name: /choose a file or photos/i }).first().click()
    await (await chooser).setFiles(outcome === "cancel" ? [] : { name: "paper.pdf", mimeType: "application/pdf", buffer: ONE_PAGE_PDF })
    await expect(page.getByRole("heading", { name: "Mark papers" })).toBeVisible()
    await expect.poll(() => page.evaluate(() => document.activeElement?.tagName ?? "NONE"), { timeout: 3000 }).not.toBe("BODY")
  })
}

const ONE_PAGE_PDF = Buffer.from("%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R/Size 4>>\n%%EOF")

test("the file input is cleared after a pick so the same file can be chosen again", async ({ browser }) => {
  const page = await open(browser, "touch", "teacher", "/teacher/upload", "NotFoundError")
  await page.getByRole("button", { name: /scan a paper/i }).click()
  const turnOn = page.getByRole("button", { name: /turn on camera/i })
  if (await turnOn.isVisible().catch(() => false)) await turnOn.click()
  const input = page.locator('input[type="file"][multiple]').first()
  await input.setInputFiles({ name: "paper.pdf", mimeType: "application/pdf", buffer: ONE_PAGE_PDF })
  await expect(input).toHaveValue("")
})

test("desktop with a fine pointer: drop zone and file picker, never a camera", async ({ browser }) => {
  const page = await open(browser, "desktop", "student", "/student/correct")
  await expect(page.getByText(/drop/i).first()).toBeVisible()
  await expect(page.getByRole("button", { name: /turn on camera|scan/i })).toHaveCount(0)
})

const PNG = { name: "page.png", mimeType: "image/png", buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64") }

test("Scan tab after picking photos on the file route keeps the pages", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct?source=file")
  await page.locator('input[type="file"]').first().setInputFiles(PNG)
  const next = page.getByRole("button", { name: /looks right/i })
  await expect(next).toBeVisible({ timeout: 5000 })
  await page.getByRole("link", { name: /^scan a paper$/i }).click()
  await page.waitForTimeout(500)
  await expect(next).toBeVisible()
  await expect(page.getByRole("heading", { name: /scan your paper/i })).toHaveCount(0)
})

test("Scan tab after the check on the file route keeps the uploaded paper", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct?source=file")
  await page.locator('input[type="file"]').first().setInputFiles({ name: "paper.pdf", mimeType: "application/pdf", buffer: ONE_PAGE_PDF })
  await expect.poll(() => posts.length, { timeout: 5000 }).toBe(1)
  await expect(page.getByRole("button", { name: /yes, mark it/i })).toBeVisible({ timeout: 5000 })
  await page.getByRole("link", { name: /^scan a paper$/i }).click()
  await page.waitForTimeout(500)
  await expect(page.getByRole("button", { name: /yes, mark it/i })).toBeVisible()
  await expect(page.getByRole("button", { name: /turn on camera/i })).toHaveCount(0)
})

test("Close on a camera with no history behind it leaves for the dashboard", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct")
  await page.context().grantPermissions(["camera"])
  await page.getByRole("button", { name: /turn on camera/i }).click()
  await expect(page.getByRole("button", { name: "Take photo" })).toBeVisible({ timeout: 15000 })
  await page.getByRole("button", { name: "Close" }).click()
  await expect(page).toHaveURL(/\/student$/)
})

for (const kind of ["photos", "pdf"] as const) {
  test(`student pick of ${kind} from the sheet leaves focus off the body`, async ({ browser }) => {
    const page = await open(browser, "touch", "student", "/student/correct")
    await page.getByRole("button", { name: /upload a file instead/i }).click()
    const chooser = page.waitForEvent("filechooser", { timeout: 5000 })
    await page.getByRole("button", { name: kind === "photos" ? /photos/i : /pdf file/i }).first().click()
    await (await chooser).setFiles(kind === "photos" ? PNG : { name: "paper.pdf", mimeType: "application/pdf", buffer: ONE_PAGE_PDF })
    await expect.poll(() => page.evaluate(() => document.activeElement?.tagName ?? "NONE"), { timeout: 3000 }).not.toBe("BODY")
    // Photos land on the pages grid; a PDF has no grid yet, so <main> is the fallback there.
    if (kind === "photos") await expect(page.getByRole("list", { name: "Pages" })).toBeFocused()
    else await expect(page.locator("#main-content")).toBeFocused()
  })
}

// Scan from the file route, turn the camera on: Close and Back both return to "Add your paper" with the camera stopped.
for (const leave of ["Close", "Back"] as const) {
  test(`Scan from the file route then ${leave} returns to Add your paper with the camera stopped`, async ({ browser }) => {
    const page = await open(browser, "touch", "student", "/student/correct?source=file")
    await page.context().grantPermissions(["camera"])
    await page.getByRole("link", { name: /^scan a paper$/i }).click()
    await page.getByRole("button", { name: /turn on camera/i }).click()
    const take = page.getByRole("button", { name: "Take photo" })
    await expect(take).toBeVisible({ timeout: 15000 })
    if (leave === "Close") await page.getByRole("button", { name: "Close" }).click()
    else await page.goBack()
    await expect(page.getByText("Add your paper").first()).toBeVisible()
    await expect(take).toHaveCount(0)
    await expect(page).toHaveURL(/source=file/)
    // Stopped: no page is added afterwards, and a single Close/Back was enough.
    await page.waitForTimeout(2500)
    await expect(page.getByRole("button", { name: /^your pages, [1-9]/i })).toHaveCount(0)
  })
}

// Close with no history leaves the screen, so no page can show: the drop is proved by what the late shot leaves behind
// (no object URL), not by an empty tray on a screen that is gone. A camera opened afterwards still takes photos.
test("student: a photo in flight at Close is dropped, the next camera's photo is added", async ({ browser }) => {
  const page = await open(browser, "touch", "student", "/student/correct")
  await page.context().grantPermissions(["camera"])
  const blobs = await holdBlobs(page)
  const urls = await trackBlobUrls(page)
  await page.getByRole("button", { name: /turn on camera/i }).click()
  const take = page.getByRole("button", { name: "Take photo" })
  await expect(take).toBeVisible({ timeout: 15000 })
  await page.waitForTimeout(1500)
  await take.click()
  await expect.poll(blobs.held).toBe(1)
  await page.getByRole("button", { name: "Close" }).click()
  await expect(page).toHaveURL(/\/student$/)
  await releaseAndExpectNoUrlLeft(blobs, urls)
  await page.getByRole("link", { name: /^scan a paper$/i }).click()
  await page.getByRole("button", { name: /turn on camera/i }).click()
  await expect(take).toBeVisible({ timeout: 15000 })
  await expect(page.getByRole("button", { name: /^your pages, [1-9]/i })).toHaveCount(0)
  await page.waitForTimeout(1500)
  await take.click()
  await expect(page.getByRole("button", { name: /^your pages, [1-9]/i })).toBeVisible({ timeout: 5000 })
})

// Keep your place: adding a page sends the whole scan again, but the paper checked a moment ago is named again on
// the new upload (no second read), and the pages added since are marked New on the check.
test("adding a page keeps the paper: the new upload is named, not read again, and the new page is marked", async ({ browser }) => {
  const page = await open(browser, "desktop", "student", "/student/correct")
  const calls = { upload: 0, detect: 0, choose: [] as string[], removed: [] as string[] }
  const paper = { subjectCode: "0625", subjectName: "Physics", paperNumber: 4, variant: 2, sessionMonth: "May/June", sessionYear: 2023, code: "0625/42", expectedPages: 2 }
  await page.route("**/api/student/uploads**", (route) => {
    const req = route.request()
    const url = new URL(req.url())
    if (req.method() === "POST" && /\/uploads$/.test(url.pathname)) {
      calls.upload += 1
      return route.fulfill({ json: { paperId: `p${calls.upload}`, status: "queued" } })
    }
    if (req.method() === "POST" && /\/detect$/.test(url.pathname)) {
      calls.detect += 1
      return route.fulfill({ json: { schemeSource: "official", paper } })
    }
    if (req.method() === "DELETE") {
      calls.removed.push(url.pathname.split("/").slice(-1)[0])
      return route.fulfill({ status: 204, body: "" })
    }
    if (req.method() === "PUT" && /\/paper$/.test(url.pathname)) {
      calls.choose.push(url.pathname.split("/").slice(-2)[0])
      return route.fulfill({ json: { schemeSource: "official", paper } })
    }
    return route.fallback()
  })
  await page.locator('input[type="file"]').first().setInputFiles(PNG)
  await expect(page.getByRole("heading", { name: "Check the order" })).toBeVisible({ timeout: 15000 })
  await page.getByRole("button", { name: "Looks right" }).click()
  await expect(page.getByRole("heading", { name: "Check your paper" })).toBeVisible({ timeout: 15000 })
  await expect(page.getByText("0625/42")).toBeVisible()
  expect(calls).toMatchObject({ upload: 1, detect: 1, choose: [] })
  // Nothing marked New yet: this is the first check.
  await expect(page.getByText("New", { exact: true })).toHaveCount(0)

  await page.getByRole("button", { name: "Review order" }).click()
  await expect(page.getByRole("heading", { name: "Check the order" })).toBeVisible()
  // Nothing changed: Looks right goes straight back to the same check, with nothing sent.
  await page.getByRole("button", { name: "Looks right" }).click()
  await expect(page.getByRole("heading", { name: "Check your paper" })).toBeVisible()
  expect(calls.upload).toBe(1)
  expect(calls.removed).toEqual([])

  await page.getByRole("button", { name: "Review order" }).click()
  await page.getByRole("button", { name: /^Add page/ }).click()
  await page.getByRole("dialog").locator('input[type="file"]').first().setInputFiles(PNG)
  await expect(page.getByRole("heading", { name: "Check the order" })).toBeVisible()
  await expect(page.getByRole("list", { name: "Pages in order" }).getByRole("listitem").filter({ hasText: /^Page \d/ })).toHaveCount(2)
  await page.getByRole("button", { name: "Looks right" }).click()
  await expect(page.getByRole("heading", { name: "Check your paper" })).toBeVisible({ timeout: 15000 })
  await expect(page.getByText("0625/42")).toBeVisible()
  // One more upload, the same paper named again on it, and no second read.
  await expect.poll(() => calls.choose).toEqual(["p2"])
  expect(calls).toMatchObject({ upload: 2, detect: 1 })
  // The first copy is removed once the second is saved, and only that one.
  await expect.poll(() => calls.removed).toEqual(["p1"])
  await expect(page.getByText("1 new")).toBeVisible()
  await expect(page.getByText("New", { exact: true })).toHaveCount(1)

  // Change paper opens in place, with the pages kept on screen; Cancel changes nothing.
  await page.getByRole("button", { name: "No, change it" }).click()
  await expect(page.getByRole("heading", { name: "Choose your paper" })).toBeVisible()
  await expect(page.getByText("2 pages · kept")).toBeVisible()
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await page.getByRole("button", { name: "Cancel" }).click()
  await expect(page.getByRole("heading", { name: "Choose your paper" })).toHaveCount(0)
  await expect(page.getByText("0625/42")).toBeVisible()
  await expect(page.getByRole("button", { name: "No, change it" })).toBeFocused()
})

// The replaced copy is removed in the background: when that fails the student sees nothing, and the new upload,
// its paper and its New tag are exactly as if it had worked.
test("a failed removal of the first copy is silent and does not hold up the new upload", async ({ browser }) => {
  const page = await open(browser, "desktop", "student", "/student/correct")
  const calls = { upload: 0, removed: [] as string[] }
  const paper = { subjectCode: "0625", subjectName: "Physics", paperNumber: 4, variant: 2, sessionMonth: "May/June", sessionYear: 2023, code: "0625/42", expectedPages: 2 }
  await page.route("**/api/student/uploads**", (route) => {
    const req = route.request()
    const url = new URL(req.url())
    if (req.method() === "POST" && /\/uploads$/.test(url.pathname)) {
      calls.upload += 1
      return route.fulfill({ json: { paperId: `p${calls.upload}`, status: "queued" } })
    }
    if (req.method() === "POST" && /\/detect$/.test(url.pathname)) return route.fulfill({ json: { schemeSource: "official", paper } })
    if (req.method() === "PUT" && /\/paper$/.test(url.pathname)) return route.fulfill({ json: { schemeSource: "official", paper } })
    if (req.method() === "DELETE") {
      calls.removed.push(url.pathname.split("/").slice(-1)[0])
      return route.fulfill({ status: 500, json: { detail: "boom" } })
    }
    return route.fallback()
  })
  await page.locator('input[type="file"]').first().setInputFiles(PNG)
  await page.getByRole("button", { name: "Looks right" }).click()
  await expect(page.getByRole("heading", { name: "Check your paper" })).toBeVisible({ timeout: 15000 })
  await page.getByRole("button", { name: "Review order" }).click()
  await page.getByRole("button", { name: /^Add page/ }).click()
  await page.getByRole("dialog").locator('input[type="file"]').first().setInputFiles(PNG)
  await page.getByRole("button", { name: "Looks right" }).click()
  await expect(page.getByRole("heading", { name: "Check your paper" })).toBeVisible({ timeout: 15000 })
  await expect.poll(() => calls.removed).toEqual(["p1"])
  expect(calls.upload).toBe(2)
  // The check is the same as after a removal that worked: the paper, the new page, and no alert or toast.
  // Absence needs a moment to be a fact: a toast would follow the 500 within a few frames.
  await page.waitForTimeout(800)
  await expect(page.getByText("0625/42")).toBeVisible()
  await expect(page.getByText("1 new")).toBeVisible()
  await expect(page.getByRole("alert")).toHaveCount(0)
  // Read once: a negative `toContainText` waits for the text to go, and a toast would go.
  expect(await page.locator("body").innerText()).not.toMatch(/boom|couldn.t|try again|went wrong|failed/i)
  await expect(page.getByRole("button", { name: "Yes, mark it" })).toBeEnabled()
})
