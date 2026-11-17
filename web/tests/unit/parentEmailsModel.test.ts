import { describe, expect, it } from "vitest"
import type { NotificationPreferences } from "@/lib/notificationPrefs"
import { RIGHT_AWAY, WEEKLY_SUB, emailsView, rowChecked } from "@/portals/parent/screens/model/emailsModel"

function prefs(over: Partial<NotificationPreferences> = {}): NotificationPreferences {
  return {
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
    weeklySummaries: [
      { childId: "c1", childName: "Omar", subjectCode: "0580", subjectName: "Maths", enabled: true },
      { childId: "c1", childName: "Omar", subjectCode: "0625", subjectName: "Physics", enabled: false },
      { childId: "c2", childName: "Nour", subjectCode: "0580", subjectName: "Maths", enabled: true },
    ],
    ...over,
  }
}

describe("emailsView", () => {
  it("groups weekly switches per child in server order", () => {
    const view = emailsView(prefs())
    expect(view.weekly?.map((g) => [g.heading, g.rows.map((r) => [r.label, r.checked])])).toEqual([
      ["Weekly summary · Omar", [["Maths", true], ["Physics", false]]],
      ["Weekly summary · Nour", [["Maths", true]]],
    ])
    expect(view.weekly?.[0].rows[0]).toMatchObject({ key: "c1::0580", childId: "c1", subjectCode: "0580", sub: WEEKLY_SUB })
  })
  it("hides weekly for a role without it and keeps an empty list as empty", () => {
    expect(emailsView(prefs({ weeklySummaries: null })).weekly).toBeNull()
    expect(emailsView(prefs({ weeklySummaries: [] })).weekly).toEqual([])
  })
  it("shows only the right-away alerts this role actually has", () => {
    expect(emailsView(prefs()).rightAway).toEqual([
      { key: "atRiskAlert", label: "Something to look at", sub: "Marks falling or no work in a while", checked: false },
    ])
    expect(emailsView(prefs({ atRiskAlert: null })).rightAway).toEqual([])
    expect(RIGHT_AWAY.map((r) => r.key)).toEqual(["atRiskAlert"])
  })
})

describe("rowChecked", () => {
  it("shows the pending value while a save is in flight", () => {
    expect(rowChecked({ key: "k", checked: true }, new Map([["k", false]]))).toBe(false)
    expect(rowChecked({ key: "k", checked: true }, new Map())).toBe(true)
  })
})
