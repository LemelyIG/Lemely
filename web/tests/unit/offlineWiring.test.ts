import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

/**
 * Task 10 (B6b) — source-text wiring pins, the same style `swSource.test.ts`
 * and `nativeMechanics.test.ts` already use for behaviour this suite's
 * jsdom-less environment cannot exercise directly (no service worker, no
 * `PersistQueryClientProvider` render tree). Each assertion names the exact
 * symbol a later regression could silently drop while every other test still
 * passes — an import removed by an editor's "organize imports", say.
 */
const ROOT = join(import.meta.dirname, "..", "..")
const read = (path: string): string => readFileSync(join(ROOT, path), "utf8")

describe("main.tsx — persisted query cache", () => {
  const source = read("src/main.tsx")

  it("wraps the app in PersistQueryClientProvider", () => {
    expect(source).toMatch(/PersistQueryClientProvider/)
  })

  // Task 18 e2e fix: `shouldDehydrateQuery` now wires straight to
  // `shouldPersistQuery` (`lib/offline/persistAllowlist.ts`), which itself
  // requires both the allowlist AND `query.state.status === "success"` —
  // see that function's own doc comment and `persistAllowlist.test.ts` for
  // the regression this replaced `isPersistableQueryKey` alone here.
  it("dehydrates only successful, allowlisted queries via shouldPersistQuery", () => {
    expect(source).toMatch(/shouldPersistQuery/)
  })
})

describe("sw.ts — Background Sync drain", () => {
  const source = read("src/sw.ts")

  it("imports Queue from workbox-background-sync", () => {
    expect(source).toMatch(/import\s*\{[^}]*\bQueue\b[^}]*\}\s*from\s*"workbox-background-sync"/)
  })

  it("only notifies pages: without an identity the worker must never submit a paper", () => {
    expect(source).not.toMatch(/fetch\("\/api\/student\/(?:correct|uploads)"|await drainUploadQueue\(/)
    expect(source).toContain('client.postMessage({ type: "UPLOAD_QUEUE_DRAINED" })')
  })
})

describe("CorrectPaper.tsx — offline enqueue and queued banner", () => {
  const source = read("src/portals/student/screens/CorrectPaper.tsx")

  it("records the owner on enqueue, read before the upload starts", () => {
    expect(source).toMatch(/enqueueUpload\(\{\s*ownerId,/)
    expect(source.indexOf("const ownerId = getSession()?.userId")).toBeGreaterThan(-1)
    expect(source.indexOf("const ownerId = getSession()?.userId")).toBeLessThan(source.indexOf("await uploadStudentScan("))
  })

  it("hands the owner to the upload, so a 401 replay cannot send the scan under another account", () => {
    const call = source.slice(source.indexOf("await uploadStudentScan("), source.indexOf('send({ type: "sent"'))
    expect(call).toMatch(/\bownerId\b/)
  })

  it("leaves the queued banner to the app-wide shell, not the screen", () => {
    expect(source).not.toMatch(/QueuedBanner|QueuedUploadsBanner/)
    expect(read("src/portals/student/shell.tsx")).toMatch(/QueuedUploadsBanner/)
  })

  it("imports shouldQueueUpload", () => {
    expect(source).toMatch(/shouldQueueUpload/)
  })
})

describe("AuthContext.tsx — sign-out ends the session completely (H1)", () => {
  const source = read("src/lib/auth/AuthContext.tsx")

  // H1 (security review): `endSession` (`auth/storage.ts`) owns the session and persisted query cache
  // teardown for `logout`, `RequireAuth.tsx`'s stranded-session redirect and `api.ts`'s refused silent
  // refresh. It keeps the queued papers: the only deletion is the confirmed one in `logout` below.
  // The decision itself is tested in `signOut.test.ts`. These pin that every sign-out goes through it.
  it("runs every sign-out through deliberateSignOut, with the real queue behind it", () => {
    expect(source).toMatch(/return await deliberateSignOut\(\{/)
    expect(source).toContain("entry.ownerId === ownerId")
    expect(source).toContain("removePapers: (ownerId, ids) => removeUnsentUploads(ownerId, ids)")
    expect(source).toContain("end: () => endAllSessions()")
  })

  // AuthProvider sits outside the router and Modal needs one, so the confirm is mounted by the root route.
  it("leaves the confirm to SignOutConfirm, mounted once inside the router", () => {
    expect(source).not.toMatch(/confirm-modal/)
    expect(read("src/components/root-outlet.tsx").match(/<SignOutConfirm \/>/g)).toHaveLength(1)
    const confirm = read("src/components/shell/SignOutConfirm.tsx")
    expect(confirm).toMatch(/<ConfirmModal\s[^]*?confirmLabel="Sign out anyway"[^]*?cancelLabel="Keep"/)
    expect(confirm).toMatch(/onConfirm=\{\(\) => signOutPrompt\?\.answer\(true\)\}/)
    expect(confirm).toMatch(/onCancel=\{\(\) => signOutPrompt\?\.answer\(false\)\}/)
  })

  it("calls endAllSessions, not a bare clearSession", () => {
    expect(source).toMatch(/endAllSessions\(/)
    expect(source).not.toMatch(/clearSession\(/)
  })

  it.each(["src/components/shell/AccountPanel.tsx", "src/portals/auth/VerifyEmail.tsx"])('%s navigates only after deliberate sign-out', (file) => {
    expect(read(file)).toMatch(/if \(await logout\(\)\) navigate\(/)
  })

  it.each(["src/portals/settings/AccountSettings.tsx", "src/portals/settings/DeviceSettings.tsx"])('%s puts revocation inside the confirmed sign-out', (file) => {
    expect(read(file)).toMatch(/logout\(async \(\) => \{/)
  })

  it.each(["src/main.tsx", "src/lib/auth/RequireAuth.tsx", "src/lib/api.ts"])('%s ends access without deleting owned papers', (file) => {
    const code = read(file).replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, '')
    expect(code).toMatch(/endSession\(/)
    expect(code).not.toMatch(/removeUnsentUploads|logout\(/)
  })
})

describe("storage.ts — endSession clears the session-scoped query caches (H1) and keeps the papers", () => {
  const source = read("src/lib/auth/storage.ts")

  it("wires its default caches to the real query client and persister, and not to the upload queue", () => {
    expect(source).toMatch(/queryClientFor\(env\)\.clear\(\)/)
    expect(source).toMatch(/persister\.removeClient\(\)/)
    // Owner-bound papers outlive every session end the student did not choose; see sessionKeepsPapers.test.ts.
    expect(source).not.toMatch(/offline\/uploadQueue/)
  })
})
