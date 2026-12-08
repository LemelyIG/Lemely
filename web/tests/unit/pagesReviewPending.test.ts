import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { PagesReview } from "@/components/scan/PagesReview"
import type { CapturedPage, CaptureState } from "@/lib/scan/captureModel"

const noop = (): void => undefined
const page = (id: string, issue: CapturedPage["issue"] = null): CapturedPage => ({
  id,
  url: `blob:${id}`,
  originalUrl: `blob:${id}-raw`,
  sourceWidth: 100,
  sourceHeight: 140,
  quad: null,
  issue,
  edge: null,
  crop: null,
})
const review = (pages: CapturedPage[], pending?: boolean): string => {
  const capture: CaptureState = { pages, retakeId: null, flash: 0 }
  return renderToStaticMarkup(
    createElement(PagesReview, { capture, onBack: noop, onEdit: noop, onRemove: noop, onAddPage: noop, onNext: noop, onMove: noop, onSort: noop, onUnsort: noop, onPlace: noop, nextLabel: "Send for marking", pending }),
  )
}
const buttons = (html: string): string[] => [...html.matchAll(/<button\b[^>]*>/g)].map((m) => m[0])
const isDisabled = (tag: string): boolean => /\sdisabled(=|\s|>)/.test(tag)

describe("PagesReview while a send is pending", () => {
  it("leaves every control live when nothing is sending", () => {
    const tags = buttons(review([page("a"), page("b")]))
    expect(tags.length).toBeGreaterThanOrEqual(5)
    // Only the arrows that would move a page past the first or last place are off: nothing else is.
    expect(tags.filter((t) => isDisabled(t) && !/data-move=/.test(t))).toEqual([])
  })

  it("disables back, download, each page, Add page and Send, so nothing is sent twice or changes mid-send", () => {
    const tags = buttons(review([page("a"), page("b")], true))
    expect(tags.length).toBeGreaterThanOrEqual(5)
    expect(tags.filter((t) => !isDisabled(t))).toEqual([])
  })

  it("offers no Fix crop or Retake shortcut for a bad page while pending", () => {
    const html = review([page("a", "blurry")], true)
    expect(buttons(html).filter((t) => !isDisabled(t))).toEqual([])
  })
})
