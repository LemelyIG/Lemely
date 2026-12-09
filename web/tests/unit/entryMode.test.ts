import { describe, expect, it } from "vitest"
import { CAMERA_ERROR_COPY, cameraErrorKind, type CameraErrorKind } from "@/lib/scan/cameraErrors"
import { cameraAllowed, entryMode } from "@/lib/scan/entryMode"

const mm = (coarse: boolean) => (q: string) => ({ matches: q === "(pointer: coarse)" ? coarse : false }) as MediaQueryList

describe("entryMode", () => {
  it("phone opens on the camera, desktop on upload and never gets a camera", () => {
    expect(entryMode(mm(true))).toBe("camera")
    expect(entryMode(mm(false))).toBe("upload")
    expect(cameraAllowed(mm(false))).toBe(false)
    expect(cameraAllowed(undefined)).toBe(false)
  })
  it("names every camera error", () => {
    const err = (name: string) => new DOMException("x", name)
    expect(cameraErrorKind(err("NotAllowedError"))).toBe("blocked")
    expect(cameraErrorKind(err("PermissionDeniedError"))).toBe("blocked")
    expect(cameraErrorKind(err("NotFoundError"))).toBe("none")
    expect(cameraErrorKind(err("OverconstrainedError"))).toBe("none")
    expect(cameraErrorKind(err("NotReadableError"))).toBe("in_use")
    expect(cameraErrorKind(err("TrackStartError"))).toBe("in_use")
    expect(cameraErrorKind(err("SecurityError"))).toBe("insecure")
    expect(cameraErrorKind("no-getusermedia")).toBe("insecure")
    expect(cameraErrorKind(err("AbortError"))).toBe("interrupted")
    expect(cameraErrorKind(new Error("x"))).toBe("other")
    expect(CAMERA_ERROR_COPY.blocked.title).toBe("Camera is blocked")
    expect(CAMERA_ERROR_COPY.none.title).toBe("No camera found")
    expect(CAMERA_ERROR_COPY.in_use.title).toBe("Camera in use by another app")
    expect(CAMERA_ERROR_COPY.insecure.title).toBe("Camera isn’t available here")
  })
})

describe("cameraAllowed and entryMode edges", () => {
  it("asks only the coarse-pointer query", () => {
    const asked: string[] = []
    const spy = (q: string) => {
      asked.push(q)
      return { matches: true } as MediaQueryList
    }
    expect(cameraAllowed(spy)).toBe(true)
    expect(asked).toEqual(["(pointer: coarse)"])
  })
  it("a fine pointer that also reports hover on desktop stays on upload", () => {
    const desktop = (q: string) => ({ matches: q === "(pointer: fine)" || q === "(hover: hover)" }) as MediaQueryList
    expect(entryMode(desktop)).toBe("upload")
  })
  it("no matchMedia means upload", () => {
    expect(entryMode()).toBe("upload")
    expect(entryMode(undefined)).toBe("upload")
  })
  it("a matchMedia that throws falls back to upload instead of crashing the flow", () => {
    const boom = () => {
      throw new Error("not implemented")
    }
    expect(cameraAllowed(boom)).toBe(false)
    expect(entryMode(boom)).toBe("upload")
  })
  it("a matchMedia that returns nothing falls back to upload", () => {
    const empty = (() => undefined) as unknown as (q: string) => MediaQueryList
    const nul = (() => null) as unknown as (q: string) => MediaQueryList
    expect(entryMode(empty)).toBe("upload")
    expect(entryMode(nul)).toBe("upload")
  })
  it("cameraAllowed returns a real boolean", () => {
    const truthy = (() => ({ matches: 1 })) as unknown as (q: string) => MediaQueryList
    expect(cameraAllowed(truthy)).toBe(true)
    const missing = (() => ({})) as unknown as (q: string) => MediaQueryList
    expect(cameraAllowed(missing)).toBe(false)
  })
})

describe("cameraErrorKind edges", () => {
  it("reads the name off an error-like object from another realm", () => {
    expect(cameraErrorKind({ name: "NotAllowedError", message: "x" })).toBe("blocked")
    expect(cameraErrorKind({ name: "NotFoundError" })).toBe("none")
    const named = new Error("x")
    named.name = "NotReadableError"
    expect(cameraErrorKind(named)).toBe("in_use")
  })
  it("anything that is not a recognised error is other", () => {
    for (const bad of [undefined, null, 0, 42, true, "", "NotAllowedError", "boom", [], {}, { name: 5 }, { name: null }, () => 1]) {
      expect(cameraErrorKind(bad)).toBe("other")
    }
  })
  it("a DOMException with an unknown name is other", () => {
    expect(cameraErrorKind(new DOMException("x", "SyntaxError"))).toBe("other")
    expect(cameraErrorKind(new DOMException("x"))).toBe("other")
  })
  it("names are matched exactly, case and all", () => {
    expect(cameraErrorKind(new DOMException("x", "notallowederror"))).toBe("other")
    expect(cameraErrorKind(new DOMException("x", "NotAllowed"))).toBe("other")
  })
  it("prototype property names are not error names", () => {
    expect(cameraErrorKind({ name: "constructor" })).toBe("other")
    expect(cameraErrorKind({ name: "__proto__" })).toBe("other")
  })
})

describe("CAMERA_ERROR_COPY", () => {
  const kinds: CameraErrorKind[] = ["blocked", "none", "in_use", "insecure", "interrupted", "other"]

  it("has copy for every kind, no extras", () => {
    expect(Object.keys(CAMERA_ERROR_COPY).sort()).toEqual([...kinds].sort())
  })
  it("every title and body is a non-empty sentence with no exclamation mark", () => {
    for (const kind of kinds) {
      const { title, body } = CAMERA_ERROR_COPY[kind]
      expect(title.trim().length).toBeGreaterThan(0)
      expect(body.trim().length).toBeGreaterThan(0)
      expect(title).not.toContain("!")
      expect(body).not.toContain("!")
      expect(title).not.toMatch(/—/)
      expect(body).not.toMatch(/—/)
    }
  })
  it("titles are unique so the screen never repeats itself across errors", () => {
    const titles = kinds.map((k) => CAMERA_ERROR_COPY[k].title)
    expect(new Set(titles).size).toBe(titles.length)
  })
  it("the no-camera body points the student at a file or photos", () => {
    expect(CAMERA_ERROR_COPY.none.body).toMatch(/file|photos/i)
  })
})
