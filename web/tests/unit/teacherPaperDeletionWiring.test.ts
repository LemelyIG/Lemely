import { describe, expect, it } from "vitest"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { functionBody, stripComments } from "./support/jsxSource"

/*
 * Source-text gates for teacher-console paper deletion (Task 17) and the
 * fixes its review asked for. Neither `Grading.tsx` nor the hooks are
 * mountable under this suite's DOM-less Node environment (D3.20) — same
 * reasoning `recentlyDeletedWiring.test.ts` (the student-side sibling of
 * this file) records for its own gates.
 *
 * What the first group specifically guards: a real keyboard-accessibility
 * regression the review caught. `DeletePaperControl` used to render *inside*
 * `PaperCard`'s own `role="button" tabIndex={0} onKeyDown={...}` open
 * target, wrapped in an `aria-hidden="true"` div meant to stop a portaled
 * modal click from bubbling into it. That structure had two independent
 * defects: a keydown on the focused delete `<button>` (a genuine DOM
 * descendant, not a portal) still bubbled to the card's own `onKeyDown` and
 * fired `onOpen()` too, and `aria-hidden="true"` hid an *interactive*
 * control from assistive tech regardless of whether it also hid the portal
 * (the portal's actual DOM subtree lives at `document.body`, so it hid
 * nothing of the modal — it hid the button instead, before the modal even
 * opened, since the wrapper was unconditionally rendered). The fix is
 * structural — the two controls are siblings now, neither nested in the
 * other — so these gates check the structure, not just the symptom.
 */

const ROOT = join(import.meta.dirname, "..", "..")

function readSource(relativePath: string): string {
  return stripComments(readFileSync(join(ROOT, relativePath), "utf8"))
}

describe("MarkPapersConsole.tsx — deleting a paper", () => {
  const source = readSource("src/portals/teacher/papers/MarkPapersConsole.tsx")
  const sheet = readSource("src/portals/teacher/papers/LedgerSheet.tsx")

  it("lives in the paper's sheet, never inside a card's open control", () => {
    expect(sheet).toContain("onDelete ? (")
    expect(readSource("src/portals/teacher/papers/LedgerCard.tsx")).not.toMatch(/Delete/)
  })

  it("offers delete only to the uploader with the role's permission", () => {
    expect(source).toContain('useCan("manage_classes")')
    expect(source).toContain("sheetPaper?.canDelete && canDeleteRole")
  })

  it("names the real retention window rather than a vague 'for a while'", () => {
    expect(source).toMatch(/RETENTION_DAYS/)
    expect(source).not.toMatch(/for a while/)
  })
})

describe("useTeacherApi.ts — useDeleteTeacherPaper refreshes from the server", () => {
  const source = readSource("src/lib/hooks/useTeacherApi.ts")

  it("invalidates the console list's own query key rather than trusting an optimistic removal", () => {
    const body = functionBody(source, "useDeleteTeacherPaper")
    expect(body).toContain("invalidateQueries")
    expect(body).toMatch(/\["teacher", "papers"\]/)
  })

  it("also invalidates the deleted list, the surface the row moves to", () => {
    const body = functionBody(source, "useDeleteTeacherPaper")
    expect(body).toMatch(/deletedTeacherPapersKey/)
  })

  it("also invalidates the review queue, so a withdrawn item stops showing there", () => {
    const body = functionBody(source, "useDeleteTeacherPaper")
    expect(body).toMatch(/\["teacher", "review"\]/)
  })

  it("also invalidates the overview, so the 'Need your eyes' count stops being stale", () => {
    const body = functionBody(source, "useDeleteTeacherPaper")
    expect(body).toMatch(/\["teacher", "overview"\]/)
  })

  it("useRestoreTeacherPaper invalidates the same review-queue and overview surfaces", () => {
    const body = functionBody(source, "useRestoreTeacherPaper")
    expect(body).toMatch(/\["teacher", "review"\]/)
    expect(body).toMatch(/\["teacher", "overview"\]/)
  })
})

describe("unshare/reshare hooks — the review queue moves with them (R3)", () => {
  const source = readSource("src/lib/hooks/useTeacherApi.ts")

  it("useUnshareClassPaper invalidates the review queue prefix", () => {
    const body = functionBody(source, "useUnshareClassPaper")
    expect(body).toMatch(/\["teacher", "review"\]/)
  })

  it("useReshareClassPaper invalidates the review queue prefix", () => {
    const body = functionBody(source, "useReshareClassPaper")
    expect(body).toMatch(/\["teacher", "review"\]/)
  })

  it("neither hook invalidates the papers key separately — the class prefix already covers it", () => {
    const unshareBody = functionBody(source, "useUnshareClassPaper")
    const reshareBody = functionBody(source, "useReshareClassPaper")
    expect(unshareBody).not.toMatch(/"class", classId, "papers"/)
    expect(reshareBody).not.toMatch(/"class", classId, "papers"/)
  })
})

describe("reviewWithdrawn's showTeacherOnly prop — only the teacher mount passes it", () => {
  it("teacher/index.tsx passes showTeacherOnly", () => {
    const source = readSource("src/portals/teacher/index.tsx")
    expect(source).toContain("<NotificationSettingsSection showTeacherOnly />")
  })

  it("student/index.tsx does not", () => {
    const source = readSource("src/portals/student/index.tsx")
    expect(source).toContain("<NotificationSettingsSection />")
    expect(source).not.toMatch(/NotificationSettingsSection[^>]*showTeacherOnly/)
  })

  it("the top-level /settings/notifications lane (parent, admin) does not", () => {
    const source = readSource("src/portals/settings/NotificationSettings.tsx")
    expect(source).toContain("<NotificationSettingsSection />")
    const body = functionBody(source, "NotificationSettings")
    expect(body).not.toMatch(/showTeacherOnly/)
  })
})
