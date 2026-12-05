import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { describe, expect, it } from "vitest"
import { ReleaseStrip } from "@/portals/admin/screens/reference/ReleaseStrip"

/* Plan Task 12: Reference data names the live release and points at Releases. */

const render = (env: "staging" | "production", live: { no: number; label: string; at: string; by: string | null } | null) =>
  renderToStaticMarkup(createElement(MemoryRouter, null, createElement(ReleaseStrip, { env, live })))

describe("the release strip on Reference data", () => {
  it("in production names the live release and offers a new release from staging", () => {
    const html = render("production", { no: 3, label: "R-0003", at: "2026-12-01T09:00:00+00:00", by: "ada" })
    expect(html).toContain("Live in production: R-0003")
    expect(html).toContain("by ada")
    expect(html).toContain("New release from staging")
    expect(html).toContain('href="/platform/releases"')
    expect(html).not.toMatch(/<button/)
  })

  it("in staging offers Promote to production and says students see changes only through a release", () => {
    const html = render("staging", null)
    expect(html).toContain("Promote to production")
    expect(html).toContain("Students see staging’s changes only after a release.")
    expect(html).not.toContain("Live in production")
  })

  it("in production with nothing released says so", () => {
    expect(render("production", null)).toContain("Nothing released to production yet.")
  })
})
