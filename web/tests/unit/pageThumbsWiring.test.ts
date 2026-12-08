import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

const read = (p: string) => readFileSync(join(import.meta.dirname, "..", "..", "src", p), "utf8")
const correct = read("portals/student/screens/CorrectPaper.tsx")
const board = read("portals/student/screens/MarkingPaper.tsx")

describe("instant page thumbnails (student)", () => {
  it("draws a picked PDF's pages in the browser and shows photos from their local urls", () => {
    expect(correct).toContain("usePdfThumbs(flow.file ?? null)")
    expect(correct).toContain("capture.pages.map((p) => p.url)")
  })

  it("shows the local pages while sending and on the check step", () => {
    const sending = correct.slice(correct.indexOf('case "sending":'), correct.indexOf('case "check":'))
    expect(sending).toContain("pages={pageThumbs}")
    const check = correct.slice(correct.indexOf('case "check":'))
    expect(check).toContain("thumbs={pageThumbs.filter")
  })

  it("hands the thumbnails to the marking board before leaving, and never frees a stashed url", () => {
    const confirm = correct.slice(correct.indexOf("onConfirm="))
    expect(confirm.indexOf("stashThumbs(")).toBeGreaterThan(-1)
    expect(confirm.indexOf("stashThumbs(")).toBeLessThan(confirm.indexOf("navigate("))
    expect(correct).toContain("revokeUnlessStashed(p.url)")
    expect(correct).not.toContain("URL.revokeObjectURL(p.url)")
  })

  it("the marking board shows what it was handed", () => {
    expect(board).toContain("useHandedThumbs(paperId)")
    expect(board).toContain("pages={handed}")
  })
})

describe("instant first-page previews (teacher)", () => {
  const upload = read("portals/teacher/screens/upload/MarkPapers.tsx")
  it("draws each picked file's first page before and while it uploads, and frees the urls on leave", () => {
    const onFiles = upload.slice(upload.indexOf("async function onFiles"), upload.indexOf("// K40"))
    expect(onFiles.indexOf("attachThumb(")).toBeGreaterThan(-1)
    expect(onFiles.indexOf("attachThumb(")).toBeLessThan(onFiles.indexOf("await sendFiles("))
    expect(upload).toContain("firstPageThumb(file)")
    expect(upload).toContain("thumbUrls.current.forEach")
  })
})

describe("teacher Open", () => {
  it("goes to the row's results page, and does nothing for a row that has none (decision 9: no Open is offered there)", () => {
    const src = read("portals/teacher/screens/upload/MarkPapers.tsx")
    expect(src).toMatch(/case "open":\s+if \(row\.openTo === "pick-class"\)[^\n]*\n\s+return row\.openTo \? navigate\(row\.openTo\) : undefined/)
    expect(src).not.toContain('row.openTo ?? "/teacher/review"')
  })
})

describe("board Upload mark scheme", () => {
  it("attaches the scheme to the paper already sent and restarts marking, not a fresh scan", () => {
    expect(board).toContain("useAttachMarkScheme")
    expect(board).toMatch(/onUploadScheme=\{\(\) => schemeInput\.current\?\.click\(\)\}/)
    expect(board).toMatch(/attachScheme\.mutate\(\{ paperId, file: f \}/)
    expect(board).toMatch(/onSuccess: \(\) => void startRun\(\)/)
    expect(board).not.toMatch(/onUploadScheme=\{\(\) => navigate/)
  })
})
