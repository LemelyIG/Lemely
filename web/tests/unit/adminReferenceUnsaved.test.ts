import { describe, expect, it } from "vitest"
import { leaving, watchUnload } from "@/portals/admin/screens/reference/useUnsaved"

function unload(): Event {
  return new Event("beforeunload", { cancelable: true })
}

describe("closing the tab", () => {
  it("asks first while something is unsaved, and stops asking once it is not", () => {
    const target = new EventTarget()
    let unsaved = true
    const stop = watchUnload(target, () => unsaved)
    const first = unload()
    target.dispatchEvent(first)
    expect(first.defaultPrevented).toBe(true)

    unsaved = false
    const second = unload()
    target.dispatchEvent(second)
    expect(second.defaultPrevented).toBe(false)

    unsaved = true
    stop()
    const third = unload()
    target.dispatchEvent(third)
    expect(third.defaultPrevented).toBe(false)
  })
})

describe("moving within the console", () => {
  const at = (pathname: string, search = "") => ({ pathname, search })
  it("counts another screen, dataset or view as leaving", () => {
    expect(leaving(at("/platform/reference"), at("/platform"))).toBe(true)
    expect(leaving(at("/platform/reference", "?dataset=exam_dates"), at("/platform/reference"))).toBe(true)
  })
  it("does not count staying where it is", () => {
    expect(leaving(at("/platform/reference", "?view=rows"), at("/platform/reference", "?view=rows"))).toBe(false)
  })
})
