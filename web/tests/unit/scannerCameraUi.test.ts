import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { CameraStateScreen } from "@/components/scan/CameraStateScreen"
import { PageStack } from "@/components/scan/PageStack"
import { STACK_IN_KEYFRAMES } from "@/components/scan/styles"
import { CAMERA_ERROR_COPY } from "@/lib/scan/cameraErrors"

const noop = (): void => undefined

function screen(kind: Parameters<typeof CameraStateScreen>[0]["kind"], embedded = false): string {
  return renderToStaticMarkup(createElement(CameraStateScreen, { kind, onPrimary: noop, onUpload: noop, onClose: noop, embedded }))
}

describe("CameraStateScreen", () => {
  it("asks for a tap before touching the camera", () => {
    const html = screen("tap")
    expect(html).toContain("Scan your paper")
    expect(html).toContain("Turn on camera")
    expect(html).toContain("Upload a file instead")
    expect(html).not.toContain('role="alert"')
  })

  it("shows no action buttons while starting", () => {
    const html = screen("starting")
    expect(html).toContain("Starting camera")
    expect(html).not.toContain("Turn on camera")
    expect(html).not.toContain("Upload a file instead")
  })

  it("announces each camera error with its copy and a retry", () => {
    const html = screen("blocked")
    expect(html).toContain('role="alert"')
    expect(html).toContain(CAMERA_ERROR_COPY.blocked.title.replace(/'/g, "&#x27;"))
    expect(html).toContain("Try again")
  })

  it("embedded variant relabels the primary and drops body and close", () => {
    const html = screen("tap", true)
    expect(html).toContain("Open camera")
    expect(html).not.toContain('aria-label="Close"')
    expect(html).not.toContain("photograph each page")
  })
})

describe("PageStack", () => {
  const stack = (count: number, error = false): string =>
    renderToStaticMarkup(createElement(PageStack, { count, error, flash: 0, onOpen: noop }))

  it("is disabled and badge-less when empty", () => {
    const html = stack(0)
    expect(html).toContain("disabled")
    expect(html).not.toContain("<b ")
  })

  it("labels and badges the page count", () => {
    const html = stack(3)
    expect(html).toContain('aria-label="Your pages, 3"')
    expect(html).toContain(">3</b>")
  })

  it("turns the badge red when a page needs a retake", () => {
    expect(stack(2, true)).toContain("bg-error")
    expect(stack(2, false)).not.toContain("bg-error")
  })
})

describe("keyframes", () => {
  it("declares the stack and quad animations the components reference", () => {
    expect(STACK_IN_KEYFRAMES).toContain("@keyframes stack-in")
    expect(STACK_IN_KEYFRAMES).toContain("@keyframes quad-flash")
  })
})

describe("ScannerCamera close guard (source-text gate: the component needs a camera to render)", () => {
  it("invalidates only shots taken before Close, never a permanent flag", async () => {
    const { readFileSync } = await import("node:fs")
    const src = readFileSync(new URL("../../src/components/scan/ScannerCamera.tsx", import.meta.url), "utf8")
    expect(src).not.toMatch(/closedRef/)
    expect(src).toMatch(/shotGen !== closeGen\.current/)
  })
})
