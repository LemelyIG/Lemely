// @vitest-environment jsdom
import "./support/dom-setup"
import { createElement as h } from "react"
import { render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { describe, expect, it, vi } from "vitest"

/* The top bar's "Upgrade plan": only for a free account that can buy, linking to the role's plans. */

const s = vi.hoisted(() => ({ data: undefined as unknown }))
vi.mock("@/lib/hooks/useBillingApi", () => ({ useBillingSummary: () => ({ data: s.data }) }))

import { UpgradePlanButton } from "@/components/billing/upgrade-plan-button"

const summary = (over: Record<string, unknown>) => ({ canManage: true, subscription: null, ...over })

function mount(role: "student" | "teacher", path = `/${role}`) {
  return render(h(MemoryRouter, { initialEntries: [path] }, h(UpgradePlanButton, { role })))
}

describe("UpgradePlanButton", () => {
  it("links a free student to the student plans", () => {
    s.data = summary({})
    mount("student")
    expect(screen.getByRole("link", { name: "Upgrade plan" }).getAttribute("href")).toBe("/student/billing/plans")
  })

  it("links a free teacher to the teacher plans, also after a lapsed plan", () => {
    s.data = summary({ subscription: { status: "expired" } })
    mount("teacher")
    expect(screen.getByRole("link", { name: "Upgrade plan" }).getAttribute("href")).toBe("/teacher/billing/plans")
  })

  it.each(["active", "past_due"])("hides for a %s subscription", (status) => {
    s.data = summary({ subscription: { status } })
    mount("student")
    expect(screen.queryByRole("link", { name: "Upgrade plan" })).toBeNull()
  })

  it("hides while loading, when someone else manages billing, and on the plans page", () => {
    s.data = undefined
    const a = mount("student")
    expect(screen.queryByRole("link")).toBeNull()
    a.unmount()
    s.data = summary({ canManage: false })
    const b = mount("student")
    expect(screen.queryByRole("link")).toBeNull()
    b.unmount()
    s.data = summary({})
    mount("student", "/student/billing/plans")
    expect(screen.queryByRole("link")).toBeNull()
  })
})
