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

import { Emails, EmailsView } from "@/portals/parent/screens/Emails"
import { weeklyChildUnlinkedNotice } from "@/portals/parent/screens/model/emailsModel"

const base = {
  instantEmails: [
    { kind: "paper_marked", label: "A new paper is marked", enabled: false },
    { kind: "teacher_message", label: "A message from a teacher", enabled: false },
    { kind: "look_at", label: "Something to look at", enabled: false },
  ],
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
    expect(out).toContain("Right away")
    expect(out).toContain("A new paper is marked")
    expect(out).toContain("A message from a teacher")
    expect(out).toContain("Something to look at")
    expect(out).not.toContain("!")
  })
  it("empty: a first-run line when there are no subjects", () => {
    state.q = { status: "success", refetch: () => {}, data: { ...base, weeklySummaries: [] } as NotificationPreferences }
    expect(render()).toContain("Weekly email choices appear here once your child has a subject on Lemely")
  })
})

describe("Emails screen: a save in flight", () => {
  const drawPending = (pending: Map<string, boolean>) =>
    renderToStaticMarkup(
      createElement(
        MemoryRouter,
        null,
        createElement(EmailsView, {
          prefs: {
            status: "success",
            refetch: () => {},
            data: {
              ...base,
              weeklySummaries: [{ childId: "c1", childName: "Omar", subjectCode: "0580", subjectName: "Maths", enabled: true }],
            },
          } as never,
          email: "parent@example.com",
          notice: null,
          pending,
          errors: new Map(),
          onSave: () => {},
        }),
      ),
    )
  const switchTag = (out: string, name: string) => out.match(new RegExp(`<button[^>]*aria-label="${name}"[^>]*>`))?.[0] ?? ""

  it.each([
    ["instant", "paper_marked", "A new paper is marked"],
    ["weekly", "c1::0580", "Weekly Maths email for Omar"],
  ])("%s switch shows the loading state and stays focusable", (_k, key, name) => {
    const out = drawPending(new Map([[key, true]]))
    const tag = switchTag(out, name)
    expect(tag).toContain('aria-busy="true"')
    expect(tag).toContain('aria-disabled="true"')
    // A native `disabled` would drop keyboard focus from the switch mid-save.
    expect(tag).not.toMatch(/\sdisabled(=|\s|>)/)
    expect(out).toContain("animate-spin motion-reduce:animate-none")
  })

  it("an idle switch shows no loading state", () => {
    const tag = switchTag(drawPending(new Map()), "A new paper is marked")
    expect(tag).not.toContain("aria-busy")
    expect(tag).not.toContain("aria-disabled")
  })
})

describe("Emails screen: a child who is not linked any more", () => {
  const draw = (weeklySummaries: NotificationPreferences["weeklySummaries"], notice: string | null) =>
    renderToStaticMarkup(
      createElement(
        MemoryRouter,
        null,
        createElement(EmailsView, {
          prefs: { status: "success", refetch: () => {}, data: { ...base, weeklySummaries } } as never,
          email: "parent@example.com",
          notice,
          pending: new Map(),
          errors: new Map(),
          onSave: () => {},
        }),
      ),
    )
  const maya = { childId: "c2", childName: "Maya", subjectCode: "0580", subjectName: "Maths", enabled: true }

  it("keeps the sentence on the page after the reload has dropped the child's rows", () => {
    const out = draw([maya], weeklyChildUnlinkedNotice("Omar"))
    expect(out).not.toContain("Weekly summary · Omar")
    expect(out).toContain("Weekly summary · Maya")
    expect(out).toContain("Omar isn&#x27;t linked to your account")
    expect(out).toMatch(/role="status"[^>]*>.*Omar isn&#x27;t linked/s)
  })

  it("keeps it when that was the only child, beside the first-run line", () => {
    const out = draw([], weeklyChildUnlinkedNotice("Omar"))
    expect(out).toContain("Omar isn&#x27;t linked to your account")
    expect(out).toContain("Weekly email choices appear here once your child has a subject on Lemely")
  })

  it("draws no notice when there is nothing to say", () => {
    expect(draw([maya], null)).not.toContain('role="status"')
  })
})
