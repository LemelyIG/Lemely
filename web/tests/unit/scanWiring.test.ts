import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { subscribePointer } from "@/lib/scan/entryMode"
import { FixCrop } from "@/components/scan/FixCrop"
import { DropVeil } from "@/components/scan/DropVeil"

/* The pointer rule, checked on behaviour: a fake MediaQueryList for the subscription, the rendered output for the rest. */
afterEach(() => vi.unstubAllGlobals())

function stubPointer(coarse: boolean) {
  vi.stubGlobal("window", { matchMedia: (q: string) => ({ matches: q.includes("coarse") ? coarse : false, addEventListener: () => undefined, removeEventListener: () => undefined }) })
}

describe("subscribePointer follows the pointer", () => {
  it("re-subscribes to the coarse query, and unsubscribes on cleanup", () => {
    const add = vi.fn(); const remove = vi.fn()
    vi.stubGlobal("window", { matchMedia: () => ({ matches: false, addEventListener: add, removeEventListener: remove }) })
    const onChange = vi.fn()
    const off = subscribePointer(onChange)
    expect(add).toHaveBeenCalledWith("change", onChange)
    off()
    expect(remove).toHaveBeenCalledWith("change", onChange)
  })
})

describe("Retake shows only where there is a camera", () => {
  const page = { id: "p", url: "blob:p", originalUrl: "blob:p", sourceWidth: 10, sourceHeight: 10, quad: null, issue: null, edge: null, crop: null }
  const crop = () => renderToStaticMarkup(createElement(FixCrop, { page, pageNo: 1, onSave: () => undefined, onRetake: () => undefined, onDelete: () => undefined, onBack: () => undefined }))
  it("has Retake on a touch screen and not on a fine pointer", () => {
    stubPointer(true)
    expect(crop()).toContain("Retake")
    stubPointer(false)
    expect(crop()).not.toContain("Retake")
  })
})

describe("the drop veil", () => {
  const veil = () => renderToStaticMarkup(createElement(DropVeil, { show: true, onDropFiles: () => undefined }))
  it("never draws on a touch screen", () => {
    stubPointer(true)
    expect(veil()).toBe("")
  })
})

describe("screenKey on the student scan flow", () => {
  it("ignores ?source=file so dropping it once work exists does not remount the screen", async () => {
    const { screenKey } = await import("../../src/lib/nav/screenKey.ts")
    expect(screenKey({ pathname: "/student/correct", search: "?source=file" })).toBe(screenKey({ pathname: "/student/correct", search: "" }))
    expect(screenKey({ pathname: "/student/correct/p1", search: "" })).not.toBe(screenKey({ pathname: "/student/correct", search: "" }))
  })
})
