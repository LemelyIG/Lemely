import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import { SETTINGS_SERVICE_FAILURE, settingsSaveFailureMessage } from "@/lib/settingsOutcome"

/*
 * `settingsSaveFailureMessage` is shared by the Account, Device, Notification
 * and Profile settings of every role. A 404 there is a missing profile row, not
 * a child, so it must never be answered with a sentence about a child.
 */
describe("settingsSaveFailureMessage", () => {
  it("answers a 404 with the general sentence, and never mentions a child", () => {
    const message = settingsSaveFailureMessage(new ApiError(404, "Not found"))
    expect(message).toBe(SETTINGS_SERVICE_FAILURE)
    expect(message).not.toMatch(/child/i)
  })

  it("keeps the general sentence for a server failure", () => {
    expect(settingsSaveFailureMessage(new ApiError(500, "boom"))).toBe(SETTINGS_SERVICE_FAILURE)
  })
})
