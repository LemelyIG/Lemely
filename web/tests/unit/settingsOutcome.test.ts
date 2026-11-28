import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import {
  SETTINGS_CHILD_UNLINKED,
  SETTINGS_SERVICE_FAILURE,
  settingsSaveFailureMessage,
} from "@/lib/settingsOutcome"

describe("settingsSaveFailureMessage", () => {
  it("says an unlinked child is no longer linked, not that the service failed", () => {
    const message = settingsSaveFailureMessage(new ApiError(404, "Not found"))
    expect(message).toBe(SETTINGS_CHILD_UNLINKED)
    expect(message).not.toBe(SETTINGS_SERVICE_FAILURE)
  })

  it("keeps the generic sentence for a server failure", () => {
    expect(settingsSaveFailureMessage(new ApiError(500, "boom"))).toBe(SETTINGS_SERVICE_FAILURE)
  })
})
