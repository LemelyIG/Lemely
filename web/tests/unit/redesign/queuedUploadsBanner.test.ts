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

describe("QueuedUploadsBannerView, papers that could not send", () => {
  const view = (props: { count?: number; failedCount?: number; hideWaiting?: boolean }) =>
    renderToStaticMarkup(
      createElement(QueuedUploadsBannerView, { count: 0, onRetry: () => {}, onRetryFailed: () => {}, onRemoveFailed: () => {}, ...props }),
    )

  it("names one failed paper as an alert with Try again and Remove", () => {
    const html = view({ failedCount: 1 })
    expect(html).toContain('role="alert"')
    expect(html).toContain("1 paper couldn&#x27;t send")
    expect(html).toMatch(/<button[^>]*type="button"[^>]*>Try again<\/button>/)
    expect(html).toMatch(/<button[^>]*type="button"[^>]*>Remove<\/button>/)
    expect(html).not.toContain("waiting to send")
  })

  it("plurals the count and never shouts", () => {
    const html = view({ failedCount: 2 })
    expect(html).toContain("2 papers couldn&#x27;t send")
    expect(html).not.toContain("!")
  })

  it("shows the failed strip and the waiting strip side by side when there are both", () => {
    const html = view({ count: 2, failedCount: 1 })
    expect(html).toContain("1 paper couldn&#x27;t send")
    expect(html).toContain("2 papers waiting to send")
  })

  it("keeps every button a 44px target", () => {
    const classes = [...view({ count: 1, failedCount: 1 }).matchAll(/<button[^>]*class="([^"]*)"/g)].map((m) => m[1])
    expect(classes).toHaveLength(3)
    for (const c of classes) expect(c).toContain("min-h-11")
  })

  it("hides only the waiting strip on the scan screen: a failed paper is shown on every page", () => {
    expect(view({ count: 3, hideWaiting: true })).toBe("")
    const html = view({ count: 3, failedCount: 1, hideWaiting: true })
    expect(html).toContain("1 paper couldn&#x27;t send")
    expect(html).not.toContain("waiting to send")
  })
})

/*
 * Source pins, the suite's convention for a render tree this node environment cannot mount (see
 * `vitest.config.ts`). What they guard: the banner is one element that is always in the shell, so
 * the queue hook mounts once per session and going Home, Scan, Home never drains again.
 */
it("Remove opens a confirmation; only its confirm handler deletes the displayed ids", () => {
  const source = stripComments(fs.readFileSync(path.join(import.meta.dirname, "../../../src/components/scan/QueuedUploadsBanner.tsx"), "utf8"))
  expect(source).toMatch(/onRemoveFailed=\{\(\) => setRemoval\(\{ ids: entries\.filter\(\(entry\) => entry\.failed\)/)
  expect(source).toMatch(/<ConfirmModal\b[^]*?onConfirm=\{\(\) => \{\s*removeFailed\(removal\.ids\)/)
  expect(source.match(/\bremoveFailed\(/g)).toHaveLength(1)
})

describe("student shell mounts the queued banner", () => {
  const source = stripComments(
    fs.readFileSync(path.join(import.meta.dirname, "..", "..", "..", "src/portals/student/shell.tsx"), "utf8"),
  )

  it("passes QueuedUploadsBanner through the shell's contentBanner slot, once", () => {
    expect(source.match(/<QueuedUploadsBanner\b/g)).toHaveLength(1)
    expect(source).toMatch(/contentBanner=\{<QueuedUploadsBanner\b/)
  })

  it("never mounts it conditionally: the scan screen is a prop, not an unmount", () => {
    expect(source).toMatch(/contentBanner=\{<QueuedUploadsBanner hideWaiting=\{onScanScreen\} \/>\}/)
    expect(source).not.toMatch(/[?:&|]\s*<QueuedUploadsBanner/)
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
