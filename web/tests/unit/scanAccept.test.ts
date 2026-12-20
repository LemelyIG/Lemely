import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { SCAN_ACCEPT, SCHEME_ACCEPT } from "@/lib/scanAccept"

/*
 * Final review, item 10 and #276 item 3 · The upload pickers offer only what
 * the server takes.
 *
 * The server refuses every image format outside its allowlist
 * (`lemely/io/scan_limits.py` `SCAN_IMAGE_FORMATS`: JPEG, PNG, TIFF, WebP,
 * BMP), so `accept="application/pdf,image/*"` let a student or teacher pick a
 * GIF or HEIC only to have the upload refused. The pickers name the accepted
 * types instead, from one constant, and no upload input is left on
 * `image/*`.
 *
 * The mark scheme is narrower again: the server parses it as a PDF only
 * (`DeterministicMarkSchemeParser`), so the three scheme pickers take
 * `SCHEME_ACCEPT` and every other picker takes `SCAN_ACCEPT`. The mark-scheme
 * library's picker is among them (final review R1, minor 8), so a drift there
 * is caught too.
 */

const screens = [
  ["src", "portals", "student", "screens", "CorrectPaper.tsx"],
  ["src", "components", "scan", "DropZone.tsx"],
  ["src", "portals", "teacher", "screens", "MarkSchemes.tsx"],
] as const

const schemeInputs = new Set(["scheme-file", "library-scheme-file"])

const readScreen = (parts: readonly string[]) =>
  readFileSync(join(import.meta.dirname, "..", "..", ...parts), "utf8")

/**
 * The opening tag that starts at `start`: up to the first `>` outside a `{...}`
 * expression and outside quotes (#298 item 7). Stopping at the first `>` of
 * any kind cut a tag short at an arrow function or a quoted `>`, and every
 * attribute after it went unread.
 */
const openingTag = (source: string, start: number) => {
  let depth = 0
  let quote: string | null = null
  for (let at = start; at < source.length; at += 1) {
    const char = source[at]
    if (quote) {
      if (char === "\\") at += 1
      else if (char === quote) quote = null
    } else if (char === '"' || char === "'" || char === "`") quote = char
    else if (char === "{") depth += 1
    else if (char === "}") depth -= 1
    else if (char === ">" && depth === 0) return source.slice(start, at + 1)
  }
  return source.slice(start)
}

/** Each `<input` / `<FileDrop` opening tag's `id` and `accept` expression. */
const pickers = (source: string) =>
  [...source.matchAll(/<(?:input|FileDrop)\b/g)].map((found) => {
    const tag = openingTag(source, found.index)
    return {
      id: /\bid="([^"]+)"/.exec(tag)?.[1],
      accept: /\baccept=\{?([^\s>}]+)\}?/.exec(tag)?.[1],
    }
  })

describe("pickers", () => {
  it("reads a tag whose attributes hold a `>` before its accept", () => {
    const source = `<input id="scheme-file" onChange={(event) => pick(event)} title="a > b" accept={SCHEME_ACCEPT} />`
    expect(pickers(source)).toEqual([{ id: "scheme-file", accept: "SCHEME_ACCEPT" }])
  })
})

describe("SCAN_ACCEPT", () => {
  it("names PDF and the five allowlisted image types, and nothing else", () => {
    expect(SCAN_ACCEPT).toBe(
      "application/pdf,image/jpeg,image/png,image/tiff,image/webp,image/bmp",
    )
  })
})

describe("SCHEME_ACCEPT", () => {
  it("is PDF only, because the mark scheme is parsed as a PDF", () => {
    expect(SCHEME_ACCEPT).toBe("application/pdf")
  })
})

describe("upload pickers", () => {
  it.each(screens.map((parts) => [parts.join("/"), parts] as const))("%s names its accept list from the constants", (_name, parts) => {
    const source = readScreen(parts)
    expect(source).not.toContain("image/*")
    const withAccept = pickers(source).filter((picker) => picker.accept !== undefined)
    expect(withAccept.length).toBeGreaterThan(0)
    for (const picker of withAccept) {
      const expected = schemeInputs.has(picker.id ?? "") ? "SCHEME_ACCEPT" : "SCAN_ACCEPT"
      expect(picker.accept, `picker ${picker.id}`).toBe(expected)
    }
  })

  it("covers every mark-scheme picker", () => {
    const ids = screens.flatMap((parts) => pickers(readScreen(parts)).map((picker) => picker.id))
    for (const id of schemeInputs) expect(ids).toContain(id)
  })
})
