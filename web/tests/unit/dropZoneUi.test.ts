import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { DropVeil } from "@/components/scan/DropVeil"
import { DropZone } from "@/components/scan/DropZone"

const noop = (): void => undefined
const zone = (over: Partial<Parameters<typeof DropZone>[0]> = {}): string =>
  renderToStaticMarkup(createElement(DropZone, { role: "student", onFiles: noop, onPickScheme: noop, schemeName: null, error: null, ...over }))

describe("DropZone", () => {
  it("speaks to a student about one paper", () => {
    const html = zone()
    expect(html).toContain("Drop your paper here")
    expect(html).toContain("Choose files")
    expect(html).toContain("PDF, JPG or PNG · up to 25 MB")
  })
  it("speaks to a teacher about whole class sets", () => {
    expect(zone({ role: "teacher" })).toContain("Drop scanned papers here")
  })
  it("tells a teacher to put each name on the cover page, and a student nothing of the sort", () => {
    expect(zone({ role: "teacher" })).toContain("For a class set, make sure each student’s name is on their cover page.")
    expect(zone()).not.toContain("cover page")
  })
  it("shows the chosen mark scheme and an error", () => {
    const html = zone({ schemeName: "ms.pdf", error: "Pick one PDF or a set of photos, not both." })
    expect(html).toContain("Mark scheme: ms.pdf")
    expect(html).toContain('role="alert"')
  })
  it("the file input accepts only scan types and is hidden", () => {
    expect(zone()).toMatch(/<input[^>]*accept="application\/pdf,image\/jpeg[^"]*"[^>]*hidden/)
  })
  it("uses tokens, not raw type or radius", () => {
    expect(zone()).not.toMatch(/text-\[\d+(\.\d+)?px\]|rounded-\[\d+px\]/)
  })
})

describe("DropVeil", () => {
  it("renders nothing until files are dragged over", () => {
    expect(renderToStaticMarkup(createElement(DropVeil, { show: false, onDropFiles: noop }))).toBe("")
  })
  it("names the action and offsets for the rail only in the shell", () => {
    const html = renderToStaticMarkup(createElement(DropVeil, { show: true, onDropFiles: noop }))
    expect(html).toContain("Drop to start marking")
    expect(html).not.toContain("shell-lg:")
    expect(renderToStaticMarkup(createElement(DropVeil, { show: true, onDropFiles: noop, inShell: true }))).toContain("shell-lg:")
  })
})
