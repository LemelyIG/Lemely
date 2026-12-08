// @vitest-environment happy-dom
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { act, createElement as h } from "react"
import { createRoot, type Root } from "react-dom/client"
import { PDFDocument } from "pdf-lib"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import type { NormalPage } from "@/lib/scan/normalisePage"
import { useNormalisedPages } from "@/lib/scan/useNormalisedPages"

/*
 * The hook the scan screens use: pages are made ready as they appear, and the Send step only waits
 * for what is not ready. `normalisePage` is a spy (each page answers with a header-only JPEG so the
 * PDF is real), `fetch` serves each page's url as its bytes.
 */
const { normalise } = vi.hoisted(() => ({ normalise: vi.fn() }))
vi.mock("@/lib/scan/normalisePage", async (original) => ({
  ...(await original<typeof import("@/lib/scan/normalisePage")>()),
  normalisePage: normalise,
}))

function jpegOfSize(width: number, height: number): NormalPage {
  const u16 = (n: number): number[] => [n >> 8, n & 0xff]
  const bytes = [0xff, 0xd8, 0xff, 0xc0, 0x00, 0x11, 0x08, ...u16(height), ...u16(width), 0x03, 1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0, 0xff, 0xd9]
  return { bytes: new Uint8Array(bytes), format: "jpeg" }
}

type Assemble = (filename: string) => Promise<File>
let assemble: Assemble | null = null
let root: Root
let host: HTMLElement

function Probe({ urls }: { urls: string[] }) {
  assemble = useNormalisedPages(urls.map((url) => ({ url })))
  return null
}

const render = (urls: string[]) => act(async () => root.render(h(Probe, { urls })))
const pageCount = async (file: File): Promise<number> => (await PDFDocument.load(new Uint8Array(await file.arrayBuffer()))).getPageCount()

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  normalise.mockReset()
  normalise.mockImplementation(async () => jpegOfSize(400, 300))
  vi.stubGlobal("fetch", async (url: string) => ({ blob: async () => new Blob([url]) }))
  host = document.body.appendChild(document.createElement("div"))
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  assemble = null
  vi.unstubAllGlobals()
})

describe("useNormalisedPages", () => {
  it("makes each page ready when it appears, and Send then makes no normalise call", async () => {
    await render(["blob:a", "blob:b", "blob:c"])
    await vi.waitFor(() => expect(normalise).toHaveBeenCalledTimes(3))
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)))
    const file = await assemble!("scan.pdf")
    expect(normalise).toHaveBeenCalledTimes(3)
    expect(file.type).toBe("application/pdf")
    expect(file.name).toBe("scan.pdf")
    expect(await pageCount(file)).toBe(3)
  })

  it("starts only the new page when one is added, and sends exactly the pages on screen when one is removed", async () => {
    await render(["blob:a", "blob:b"])
    await vi.waitFor(() => expect(normalise).toHaveBeenCalledTimes(2))
    await render(["blob:a", "blob:b", "blob:c"])
    await vi.waitFor(() => expect(normalise).toHaveBeenCalledTimes(3))
    await render(["blob:a", "blob:c"])
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)))
    const file = await assemble!("scan.pdf")
    expect(normalise).toHaveBeenCalledTimes(3)
    expect(await pageCount(file)).toBe(2)
  })

  it("waits for a page that is still being made, and for no other", async () => {
    let finish!: () => void
    normalise.mockImplementation(async (blob: Blob) => {
      if ((await blob.text()) === "blob:slow") await new Promise<void>((resolve) => (finish = resolve))
      return jpegOfSize(400, 300)
    })
    await render(["blob:fast", "blob:slow"])
    await vi.waitFor(() => expect(normalise).toHaveBeenCalledTimes(2))
    let done = false
    const sending = assemble!("scan.pdf").then((file) => ((done = true), file))
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)))
    expect(done).toBe(false)
    finish()
    expect(await pageCount(await sending)).toBe(2)
    expect(normalise).toHaveBeenCalledTimes(2)
  })

  it("rejects when a page cannot be read, for the screen to show its message", async () => {
    normalise.mockRejectedValue(new Error("This page could not be decoded"))
    await render(["blob:a"])
    await expect(assemble!("scan.pdf")).rejects.toThrow()
  })
})

describe("the scan screens", () => {
  const read = (path: string): string => readFileSync(join(import.meta.dirname, "..", "..", "src", path), "utf8")

  it.each([
    ["the student screen", "portals/student/screens/CorrectPaper.tsx"],
    ["the teacher screen", "portals/teacher/screens/upload/MarkPapers.tsx"],
  ])("%s makes its pages ready as they are added, and Send only collects them", (_name, path) => {
    const source = read(path)
    expect(source).toContain("useNormalisedPages(capture.pages)")
    expect(source).toContain('assembleScan("scan.pdf")')
    expect(source).not.toContain("assemblePagesToPdf")
    expect(source).not.toMatch(/fetch\(p\.url\)/)
  })
})
