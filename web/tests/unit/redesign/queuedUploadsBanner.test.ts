import fs from "node:fs"
import path from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { QueuedUploadsBannerView } from "@/components/scan/QueuedUploadsBanner"
import { downloadUrl } from "@/components/scan/downloadBlob"
import { stripComments } from "../support/jsxSource"

const render = (count: number) => renderToStaticMarkup(createElement(QueuedUploadsBannerView, { count, onRetry: () => {} }))

describe("QueuedUploadsBannerView", () => {
  it("renders nothing when the queue is empty", () => {
    expect(render(0)).toBe("")
  })

  it("names one waiting paper as a polite status with a Try now button", () => {
    const html = render(1)
    expect(html).toContain('role="status"')
    expect(html).toContain("1 paper waiting to send")
    expect(html).toMatch(/<button[^>]*type="button"[^>]*>Try now<\/button>/)
  })

  it("shows the send in progress on a disabled button while a nudge is running", () => {
    const html = renderToStaticMarkup(createElement(QueuedUploadsBannerView, { count: 1, onRetry: () => {}, sending: true }))
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Sending…<\/button>/)
    expect(html).not.toContain("Try now")
  })

  it("plurals the count", () => {
    expect(render(3)).toContain("3 papers waiting to send")
  })

  it("keeps the button a 44px target and the text at least 12px", () => {
    const html = render(2)
    expect(html.match(/<button[^>]*class="([^"]*)"/)?.[1]).toContain("min-h-11")
    expect(html).not.toMatch(/text-\[(?:[0-9]|1[01])px\]/)
  })
})

describe("student shell mounts the queued banner", () => {
  const source = stripComments(
    fs.readFileSync(path.join(import.meta.dirname, "..", "..", "..", "src/portals/student/shell.tsx"), "utf8"),
  )

  it("passes QueuedUploadsBanner through the shell's banner slot, once", () => {
    expect(source.match(/<QueuedUploadsBanner\b/g)).toHaveLength(1)
    expect(source).toMatch(/banner=\{[^}]*<QueuedUploadsBanner/s)
  })

  it("leaves it off the scan screen, which shows its own saved uploads", () => {
    expect(source).toMatch(/banner=\{\s*onScanScreen\s*\?\s*null\s*:\s*<QueuedUploadsBanner/)
  })
})

describe("downloadUrl", () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it("clicks a download link for the file, removes it, and revokes the URL after a beat", () => {
    vi.useFakeTimers()
    const anchor = { href: "", download: "", click: vi.fn(), remove: vi.fn() }
    const appendChild = vi.fn()
    const revokeObjectURL = vi.fn()
    vi.stubGlobal("document", { createElement: () => anchor, body: { appendChild } })
    vi.stubGlobal("URL", { revokeObjectURL })

    downloadUrl("blob:scan", "Physics paper.pdf")

    expect(anchor.href).toBe("blob:scan")
    expect(anchor.download).toBe("Physics paper.pdf")
    expect(appendChild).toHaveBeenCalledWith(anchor)
    expect(anchor.click).toHaveBeenCalledOnce()
    expect(anchor.remove).toHaveBeenCalledOnce()
    expect(revokeObjectURL).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1000)
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:scan")
  })
})
