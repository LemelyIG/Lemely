import { describe, expect, it } from "vitest"
import { weeklySummaryUpdate } from "@/lib/notificationPrefs"
import {
  PARENT_EMAILS_PATH,
  parentOverviewPath,
  parentSubjectPath,
  parentTopicsPath,
} from "@/portals/parent/screens/model/parentPaths"
import { parentTabs } from "@/portals/parent/shellModel"

describe("weeklySummaryUpdate", () => {
  it("sends exactly one weekly item and no other key", () => {
    expect(weeklySummaryUpdate("c1", "0580", false)).toEqual({
      weeklySummaries: [{ childId: "c1", subjectCode: "0580", enabled: false }],
    })
  })
})

describe("parent paths", () => {
  it("builds the screens' links", () => {
    expect(parentOverviewPath("c1")).toBe("/parent/children/c1")
    expect(parentSubjectPath("c1", "0580")).toBe("/parent/children/c1/subjects/0580")
    expect(parentTopicsPath("c1")).toBe("/parent/children/c1/topics")
    expect(parentTopicsPath("c1", "0580")).toBe("/parent/children/c1/topics?subject=0580")
    expect(PARENT_EMAILS_PATH).toBe("/parent/emails")
  })

  it("matches the F1 Topics tab target", () => {
    const topics = parentTabs("c1").find((t) => t.id === "topics")
    expect(parentTopicsPath("c1")).toBe(topics?.to)
  })
})
