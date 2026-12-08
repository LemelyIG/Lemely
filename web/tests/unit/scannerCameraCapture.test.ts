import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { PageStack } from "@/components/scan/PageStack"
import { stripComments } from "./support/jsxSource"

const noop = (): void => undefined
const stack = (disabled?: boolean): string =>
  renderToStaticMarkup(createElement(PageStack, { count: 2, error: false, flash: 1, onOpen: noop, disabled }))

describe("PageStack while a photo is still being made", () => {
  it("opens the pages when idle and not when disabled", () => {
    expect(stack()).not.toMatch(/<button[^>]*\sdisabled(=|\s|>)/)
    expect(stack(true)).toMatch(/<button[^>]*\sdisabled(=|\s|>)/)
  })
})

/*
 * ScannerCamera needs a camera and a canvas, which this DOM-less suite does not have, so the lines that
 * connect the tested helpers to it are pinned as text, as `markPapersWiring.test.ts` does for MarkPapers.
 */
const source = stripComments(readFileSync(join(import.meta.dirname, "..", "..", "src", "components", "scan", "ScannerCamera.tsx"), "utf8"))
const flat = source.replace(/\s+/g, " ")

describe("ScannerCamera: a photo in the making", () => {
  it("keeps Done and the page stack off until the page has reached its owner", () => {
    expect(flat).toContain("disabled={blocked || capturing}")
    expect(flat).toMatch(/<PageStack\b[^>]*disabled=\{capturing\}/)
  })

  it("ends the capturing state on every way a capture can end", () => {
    // Four exits: no 2d context, no raw blob, no corrected blob, and a delivered page.
    expect(flat.match(/endCapture\(\)/g)?.length).toBeGreaterThanOrEqual(4)
    // The flag is cleared in `endCapture` and nowhere else.
    expect(flat.match(/capturingRef\.current = false/g)).toHaveLength(1)
  })
})

describe("ScannerCamera: auto-capture re-arms on a change of scene", () => {
  it("waits for motion or a lost document after a capture, not for the next flash", () => {
    expect(flat).toContain("sceneChanged(result.delta, result.quad !== null)")
    expect(flat).toContain("awaitingChangeRef.current = true")
    expect(flat).not.toMatch(/useEffect\(\(\) => \{ armedRef\.current = true/)
  })
})
