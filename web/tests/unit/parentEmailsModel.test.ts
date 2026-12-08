import { describe, expect, it } from "vitest"
import type { NotificationPreferences } from "@/lib/notificationPrefs"
import { ApiError } from "@/lib/api"
import { settingsSaveFailureMessage } from "@/lib/settingsOutcome"
import { PARENT_INBOX_EMPTY } from "@/lib/staffInbox"
import {
  RIGHT_AWAY,
  WEEKLY_SUB,
  emailsView,
  rowChecked,
  saveFailure,
  weeklyChildUnlinkedNotice,
} from "@/portals/parent/screens/model/emailsModel"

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
    instantEmails: [
      { kind: "paper_marked", label: "A new paper is marked", enabled: false },
      { kind: "teacher_message", label: "A message from a teacher", enabled: true },
      { kind: "look_at", label: "Something to look at", enabled: false },
    ],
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
  it("promises no delivery day or schedule while the weekly sender is not built", () => {
    expect(WEEKLY_SUB).toBe("Not sent yet · grade, topics, papers")
    expect(WEEKLY_SUB).not.toMatch(/sunday|every|each|weekly/i)
  })
  it("hides weekly for a role without it and keeps an empty list as empty", () => {
    expect(emailsView(prefs({ weeklySummaries: null })).weekly).toBeNull()
    expect(emailsView(prefs({ weeklySummaries: [] })).weekly).toEqual([])
  })
  it("shows the three instant emails, off unless stored on, in the mock's order", () => {
    expect(emailsView(prefs()).rightAway.map((r) => [r.kind, r.label, r.checked])).toEqual([
      ["paper_marked", "A new paper is marked", false],
      ["teacher_message", "A message from a teacher", true],
      ["look_at", "Something to look at", false],
    ])
    expect(emailsView(prefs()).rightAway[0].sub).toBe("Within a few minutes of marking")
  })
  it("hides the section for a role without instant emails, never as switched off", () => {
    expect(emailsView(prefs({ instantEmails: null })).rightAway).toEqual([])
  })
})

describe("rowChecked", () => {
  it("shows the pending value while a save is in flight", () => {
    expect(rowChecked({ key: "k", checked: true }, new Map([["k", false]]))).toBe(false)
    expect(rowChecked({ key: "k", checked: true }, new Map())).toBe(true)
  })
})

describe("where a failed save is said", () => {
  const notFound = new ApiError(404, "Not found", "Not found")

  it("puts a weekly save for an unlinked child on the page, not on the row that is about to go", () => {
    const failure = saveFailure(notFound, "Omar")
    expect(failure.row).toBeNull()
    expect(failure.notice).toBe(weeklyChildUnlinkedNotice("Omar"))
    expect(failure.notice).toContain("Omar")
    expect(failure.notice).not.toMatch(/went wrong|signed out/i)
  })

  it("keeps a 404 from a switch that names no child on its row, with the settings wording", () => {
    const failure = saveFailure(notFound, null)
    expect(failure.notice).toBeNull()
    expect(failure.row).toBe(settingsSaveFailureMessage(notFound))
    expect(failure.row).not.toMatch(/child|linked/i)
  })

  it("keeps every other weekly failure on its row", () => {
    for (const error of [new ApiError(500, "boom"), new ApiError(0, "fetch failed"), new ApiError(422, "no"), new Error("x")]) {
      const failure = saveFailure(error, "Omar")
      expect(failure.notice).toBeNull()
      expect(failure.row).toBe(settingsSaveFailureMessage(error))
    }
  })
})

describe("right-away rows", () => {
  it("are the mock's three instant emails, in order", () => {
    expect(RIGHT_AWAY.map((r) => r.kind)).toEqual(["paper_marked", "teacher_message", "look_at"])
    expect(RIGHT_AWAY.map((r) => r.label)).toEqual([
      "A new paper is marked",
      "A message from a teacher",
      "Something to look at",
    ])
  })

  it("asks for the teacher-message opt-in in the words of what is sent", () => {
    const teacher = RIGHT_AWAY.find((r) => r.kind === "teacher_message")
    // The mail goes out for a school-wide post as well as a class post, so the consent says both.
    expect(teacher?.sub).toBe("When a teacher posts to your child’s class or school")
    expect(teacher?.sub).not.toContain("about your child")
  })

  it("keeps new copy on curly apostrophes", () => {
    for (const row of RIGHT_AWAY) {
      expect(`${row.label} ${row.sub}`).not.toContain("'")
    }
  })

  it("is the row the empty inbox names, so a rename cannot leave the inbox pointing at nothing", () => {
    const teacher = RIGHT_AWAY.find((r) => r.kind === "teacher_message")
    expect(PARENT_INBOX_EMPTY.body).toContain(`“${teacher?.label}”`)
  })
})
