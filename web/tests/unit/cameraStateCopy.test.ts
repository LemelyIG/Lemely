import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { CameraStateScreen, type CameraScreenKind } from "@/components/scan/CameraStateScreen"
import { CAMERA_ERROR_COPY, cameraRetryable, type CameraErrorKind } from "@/lib/scan/cameraErrors"

const noop = (): void => undefined
const render = (kind: CameraScreenKind, embedded = false): string =>
  renderToStaticMarkup(createElement(CameraStateScreen, { kind, onPrimary: noop, onUpload: noop, onClose: noop, embedded }))

const KINDS = Object.keys(CAMERA_ERROR_COPY) as CameraErrorKind[]
const TECHNICAL = /https?|ssl|tls|secure context|permission|getusermedia|browser api|mediadevices|\berror\b|exception/i

describe("camera failure copy", () => {
  it.each(KINDS)("%s says what happened and what to do, in plain words", (kind) => {
    const { title, body } = CAMERA_ERROR_COPY[kind]
    expect(title.length).toBeGreaterThan(0)
    expect(body.length).toBeGreaterThan(0)
    expect(`${title} ${body}`).not.toMatch(TECHNICAL)
  })

  it("only failures that a retry can fix are retryable", () => {
    expect(KINDS.filter(cameraRetryable).sort()).toEqual(["blocked", "in_use", "interrupted", "other"])
    expect(cameraRetryable("none")).toBe(false)
    expect(cameraRetryable("insecure")).toBe(false)
  })
})

describe.each(["none", "insecure"] as const)("%s: retrying cannot help", (kind) => {
  it("makes the upload action the primary and offers no retry", () => {
    const out = render(kind)
    expect(out).not.toContain("Try again")
    expect(out).toContain("Choose a file or photos")
    // The one action is the filled button, not a text link.
    expect(out).toMatch(/<button[^>]*bg-inverse-primary[^>]*>Choose a file or photos<\/button>/)
  })

  it("tells the student to use a file in its own words", () => {
    expect(CAMERA_ERROR_COPY[kind].body).toMatch(/file|photos/i)
  })
})

describe.each(["blocked", "in_use", "interrupted", "other"] as const)("%s: a retry can help", (kind) => {
  it("keeps Try again as the main button with upload as the way around", () => {
    const out = render(kind)
    expect(out).toMatch(/<button[^>]*bg-inverse-primary[^>]*>Try again<\/button>/)
    expect(out).toContain("Upload a file instead")
  })
})

describe("the tap state is a request, not an error", () => {
  it("is not an alert and is not drawn in the error colour", () => {
    const out = render("tap")
    expect(out).not.toContain('role="alert"')
    expect(out).not.toContain("text-error")
    expect(out).not.toContain("camera-off")
  })

  it("an error is an alert drawn in the error colour", () => {
    const out = render("blocked")
    expect(out).toContain('role="alert"')
    expect(out).toContain("text-error")
  })

  it("asks plainly and keeps the way around", () => {
    const out = render("tap")
    expect(out).toContain("Turn on camera")
    expect(out).toContain("Upload a file instead")
  })
})

describe("the whole screen shows, in any viewport", () => {
  it("scrolls inside its own frame instead of clipping, and centres only what fits", () => {
    const out = render("none")
    expect(out).toContain("overflow-y-auto")
    expect(out).toContain("min-h-full")
  })

  it("places the close button with logical offsets so it mirrors in RTL", () => {
    const out = render("tap")
    expect(out).toContain("start-4")
    expect(out).not.toContain("left-4")
  })
})

describe("dark theme", () => {
  const css = readFileSync(join(import.meta.dirname, "..", "..", "src", "index.css"), "utf8")
  const stage = css.slice(css.indexOf(".photo-stage {"), css.indexOf("}", css.indexOf(".photo-stage {")))

  it("the photo stage pins its text colour too, or dark theme paints dark text on the dark stage", () => {
    expect(stage).toMatch(/--md-inverse-on-surface:/)
    expect(stage).toMatch(/--color-inverse-on-surface:/)
  })
})
