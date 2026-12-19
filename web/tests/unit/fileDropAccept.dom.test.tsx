// @vitest-environment jsdom
import "./support/dom-setup"
import { createElement as h } from "react"
import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { FileDrop } from "@/components/ui/file-drop"
import { SCAN_ACCEPT, SCHEME_ACCEPT, matchesAccept } from "@/lib/scanAccept"

/*
 * #298 item 6 · A dropped file honours the picker's `accept`.
 *
 * The native picker only offers what `accept` names, but a drop bypassed it:
 * a Word file dropped on the mark-scheme field was handed to the caller and
 * sent, and only the server refused it. The drop now applies the same list.
 */

const file = (name: string, type: string) => new File([new Uint8Array(4)], name, { type })
/** Names of the files each call passed: two `File`s compare equal by value, so names tell them apart. */
const names = (mock: ReturnType<typeof vi.fn>) =>
  mock.mock.calls.map(([arg]) => (Array.isArray(arg) ? arg.map((one: File) => one.name) : (arg as File).name))
const pdf = file("scheme.pdf", "application/pdf")
const docx = file("notes.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
const png = file("page.png", "image/png")

function mount(props: Partial<Parameters<typeof FileDrop>[0]>) {
  const onFileChange = vi.fn()
  const onFilesChange = vi.fn()
  const { container } = render(
    h(FileDrop, { label: "Mark scheme", file: null, onFileChange, onFilesChange, ...props }),
  )
  const zone = container.querySelector('input[type="file"]')?.parentElement
  if (!zone) throw new Error("no drop zone")
  const drop = (...files: File[]) => fireEvent.drop(zone, { dataTransfer: { files } })
  return { onFileChange, onFilesChange, drop }
}

describe("FileDrop drop and accept", () => {
  it("reports a rejected drop without selecting a file", () => {
    const { onFileChange, drop } = mount({ accept: SCHEME_ACCEPT })
    drop(docx)
    expect(onFileChange).not.toHaveBeenCalled()
    expect(screen.getByRole("alert").textContent).toContain("notes.docx")
    expect(screen.getByLabelText("Mark scheme").getAttribute("aria-describedby"))
      .toBe(screen.getByRole("alert").parentElement?.id)

    drop(pdf)
    expect(names(onFileChange)).toEqual(["scheme.pdf"])
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("takes the first accepted file of a single-file drop", () => {
    const { onFileChange, drop } = mount({ accept: SCHEME_ACCEPT })
    drop(docx, pdf)
    expect(names(onFileChange)).toEqual(["scheme.pdf"])
  })

  it("passes only accepted files on in multiple mode", () => {
    const { onFilesChange, drop } = mount({ accept: SCAN_ACCEPT, multiple: true })
    drop(pdf, docx, png)
    expect(names(onFilesChange)).toEqual([["scheme.pdf", "page.png"]])
    expect(screen.getByRole("alert").textContent).toContain("notes.docx")
  })

  it("passes every dropped file to a caller that handles refusals", () => {
    const { onFilesChange, drop } = mount({ accept: ".pdf", filterDrop: false, multiple: true })
    drop(pdf, docx)
    drop(docx)
    expect(names(onFilesChange)).toEqual([["scheme.pdf", "notes.docx"], ["notes.docx"]])
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("takes any file when there is no accept list", () => {
    const { onFileChange, drop } = mount({})
    drop(docx)
    expect(names(onFileChange)).toEqual(["notes.docx"])
  })
})

describe("matchesAccept", () => {
  it("matches exact types, wildcards and extensions as the native picker does", () => {
    expect(matchesAccept(pdf, SCHEME_ACCEPT)).toBe(true)
    expect(matchesAccept(docx, SCHEME_ACCEPT)).toBe(false)
    expect(matchesAccept(png, "image/*")).toBe(true)
    expect(matchesAccept(pdf, "image/*")).toBe(false)
    expect(matchesAccept(file("SCAN.PDF", "application/pdf"), ".pdf")).toBe(true)
    expect(matchesAccept(png, " application/pdf , IMAGE/PNG ")).toBe(true)
  })

  it("accepts everything for an empty or missing list", () => {
    expect(matchesAccept(docx, undefined)).toBe(true)
    expect(matchesAccept(docx, "")).toBe(true)
  })

  it("lets a file with no type through, leaving it to the server", () => {
    expect(matchesAccept(file("scan.pdf", ""), SCHEME_ACCEPT)).toBe(true)
  })
})
