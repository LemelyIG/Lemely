import { describe, expect, it } from "vitest"
import { confirmControl } from "@/lib/marking/viewModel"

const ready = { canConfirm: true, detecting: false, starting: false, emailVerified: true, schemePending: false }

describe("confirmControl", () => {
  it("is live once the paper is known and nothing is in flight", () => {
    expect(confirmControl(ready)).toEqual({ label: "Yes, mark it", disabled: false })
  })

  it("holds Yes, mark it while a mark scheme is still uploading, so a paid run cannot start without it", () => {
    const held = confirmControl({ ...ready, schemePending: true })
    expect(held.disabled).toBe(true)
    expect(held.label).toBe("Adding your mark scheme…")
  })

  it("lets go again the moment the upload settles", () => {
    expect(confirmControl({ ...ready, schemePending: false }).disabled).toBe(false)
  })

  it("keeps the old holds", () => {
    expect(confirmControl({ ...ready, detecting: true }).disabled).toBe(true)
    expect(confirmControl({ ...ready, starting: true }).disabled).toBe(true)
    expect(confirmControl({ ...ready, emailVerified: false }).disabled).toBe(true)
  })

  it("offers Choose paper when there is no paper yet, and says it is adding the scheme while one uploads", () => {
    expect(confirmControl({ ...ready, canConfirm: false })).toEqual({ label: "Choose paper", disabled: false })
    expect(confirmControl({ ...ready, canConfirm: false, schemePending: true }).label).toBe("Adding your mark scheme…")
  })
})
