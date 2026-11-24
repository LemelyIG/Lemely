import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

/**
 * Pins the teacher Papers hero numerals to the two numeral size tokens.
 *
 * The approved mock sets the tile average at 44px (`t.js:37`, `r2.js:3`,
 * `final.js:13`) and the spread average at 56px (`t.css:47,129`). A scanner
 * fix once snapped the arbitrary `text-[44px]`/`text-[56px]` to the nearest
 * stock rungs, `text-5xl` (48px) and `text-6xl` (60px), which drifted both
 * numerals and was invisible to every other gate (both are real utilities that
 * resolve). `--text-numeral-lg`/`--text-numeral-xl` exist so the sizes are
 * exact; this keeps the three call sites on them.
 *
 * `Spread`'s compact variant stays on `text-5xl`: the mock's compact numeral is
 * 48px, which is exactly that rung.
 */
const ROOT = join(__dirname, "../..")
const read = (rel: string) => readFileSync(join(ROOT, rel), "utf8")

const css = read("src/index.css")
const tile = read("src/portals/teacher/papers/components/ExamTile.tsx")
const home = read("src/portals/teacher/papers/PapersHome.tsx")
const spread = read("src/portals/teacher/papers/components/Spread.tsx")
const utils = read("src/lib/utils.ts")

/** Pull a `--name: value;` declaration's value out of the stylesheet. */
function tokenValue(name: string): string | undefined {
  return css.match(new RegExp(`^\\s*--${name}\\s*:\\s*([^;]+);`, "m"))?.[1].trim()
}

describe("hero numeral tokens", () => {
  it("defines the 44px and 56px rungs, each with a line-height of 1", () => {
    expect(tokenValue("text-numeral-lg")).toBe("44px")
    expect(tokenValue("text-numeral-xl")).toBe("56px")
    expect(tokenValue("text-numeral-lg--line-height")).toBe("1")
    expect(tokenValue("text-numeral-xl--line-height")).toBe("1")
  })

  it("registers both rungs with twMerge as font sizes", () => {
    expect(utils).toMatch(/"numeral-lg"/)
    expect(utils).toMatch(/"numeral-xl"/)
  })

  it("ExamTile's average numeral uses text-numeral-lg", () => {
    expect(tile).toMatch(/font-display text-numeral-lg /)
    expect(tile).not.toMatch(/font-display text-(5xl|6xl|\[)/)
  })

  it("PapersHome's class-tile average numeral uses text-numeral-lg", () => {
    expect(home).toMatch(/font-display text-numeral-lg /)
    expect(home).not.toMatch(/font-display text-(5xl|6xl|\[)/)
  })

  it("Spread's full-size average numeral uses text-numeral-xl and its compact one stays 48px", () => {
    expect(spread).toMatch(/compact \? "text-5xl" : "text-numeral-xl"/)
    expect(spread).not.toMatch(/text-6xl/)
  })

  it("Spread's sparse (ghost) variant stacks the chart under the caption below md", () => {
    expect(spread).toMatch(/!compact && ghost && "grid-cols-1[^"]*md:grid-cols-\[auto_minmax\(0,1fr\)\]/)
    expect(spread).not.toMatch(/!compact && !ghost && "grid-cols-1/)
  })
})
