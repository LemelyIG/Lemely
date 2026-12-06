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
  it("speaks to a teacher about one PDF per student", () => {
    expect(zone({ role: "teacher" })).toContain("Drop scanned papers here")
  })
  it("gives a teacher the two cover-name lines verbatim, and a student nothing of the sort", () => {
    const html = zone({ role: "teacher" })
    expect(html).toContain("Drop one PDF per student. You can add the whole class at once.")
    expect(html).toContain("We’ll read each name from the cover page.")
    expect(html).not.toContain("whole class set in one PDF")
    expect(html).not.toContain("make sure each student’s name")
    expect(zone()).not.toContain("cover page")
  })
  it("lets a long mark-scheme filename wrap inside the zone, whole", () => {
    const name = `${"a".repeat(120)}.pdf`
    const html = zone({ role: "teacher", schemeName: name })
    expect(html).toContain(`Mark scheme: ${name}`)
    const button = html.match(/<button[^>]*>Mark scheme:/)?.[0] ?? ""
    expect(button).toContain("max-w-full")
    expect(button).toContain("min-w-0")
    expect(button).toContain("[overflow-wrap:anywhere]")
  })
  it("tells a teacher with no classes that papers are still marked, and where to add a class", () => {
    const html = zone({ role: "teacher", noClasses: true })
    expect(html).toContain("Papers are still marked. Add a class to link them to students.")
    expect(html).toMatch(/<a[^>]*href="\/teacher\/classes"[^>]*>Go to classes<\/a>/)
    expect(zone({ role: "teacher" })).not.toContain("Add a class to link them")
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
