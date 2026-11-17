import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { NotificationPreferences } from "@/lib/notificationPrefs"

type Q = { status: "pending" | "error" | "success"; data?: NotificationPreferences; error?: Error; refetch: () => void }
const state = vi.hoisted(() => ({ q: { status: "pending", refetch: () => {} } as Q }))
vi.mock("@/lib/hooks/useNotificationPrefsApi", () => ({
  useNotificationPreferences: () => state.q,
  useUpdateNotificationPreferences: () => ({ mutateAsync: () => Promise.resolve() }),
}))
vi.mock("@/lib/hooks/useMeApi", () => ({ useProfile: () => ({ data: { email: "parent@example.com" } }) }))

import { Emails } from "@/portals/parent/screens/Emails"

const base = {
  gradeReady: true,
  announcement: true,
  streakWarning: true,
  studyPlanReminder: true,
  atRiskAlert: false,
  reviewWithdrawn: null,
  bookingRequest: null,
  bookingUpdate: true,
  bookingNote: true,
  tutorAccess: true,
  tutorReview: null,
  tutorListing: null,
  parentLink: true,
  tutoringReport: null,
  quietHoursStart: null,
  quietHoursEnd: null,
} as unknown as NotificationPreferences

const render = () => renderToStaticMarkup(createElement(MemoryRouter, null, createElement(Emails)))

describe("Emails screen states", () => {
  beforeEach(() => {
    state.q = { status: "pending", refetch: () => {} }
  })
  it("loading: one h1 and a busy skeleton", () => {
    const out = render()
    expect(out).toContain("Loading email settings")
    expect(out.match(/<h1/g)).toHaveLength(1)
  })
  it("error: names the problem and offers a retry", () => {
    state.q = { status: "error", error: new Error("x"), refetch: () => {} }
    const out = render()
    expect(out).toContain("couldn’t load your email settings")
    expect(out).toContain("Try again")
  })
  it("weekly rows carry 'Weekly {Subject} email' names and the alerts section is not called Right away", () => {
    state.q = {
      status: "success",
      refetch: () => {},
      data: {
        ...base,
        weeklySummaries: [
          { childId: "c1", childName: "Omar", subjectCode: "0580", subjectName: "Maths", enabled: true },
          { childId: "c1", childName: "Omar", subjectCode: "0625", subjectName: "Physics", enabled: true },
        ],
      } as NotificationPreferences,
    }
    const out = render()
    expect(out).toContain("Weekly Maths email for Omar")
    expect(out).toContain("Weekly Physics email for Omar")
    expect(out).toContain("Weekly summary · Omar")
    expect(out).not.toContain("Right away")
    expect(out).toContain("Something to look at")
    expect(out).not.toContain("!")
  })
  it("empty: a first-run line when there are no subjects", () => {
    state.q = { status: "success", refetch: () => {}, data: { ...base, weeklySummaries: [] } as NotificationPreferences }
    expect(render()).toContain("Weekly summaries start once your child has a subject on Lemely")
  })
})
