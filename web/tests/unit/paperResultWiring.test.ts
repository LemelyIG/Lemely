import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

const ROOT = join(import.meta.dirname, "..", "..")
const read = (p: string) => readFileSync(join(ROOT, p), "utf8")
const DIR = "src/portals/student/screens/result"
/* Comments may name what the code must not do ("No confetti", "0.70 line"); the gates read code only. */
const code = (p: string) => read(p).replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "")

describe("S1 result wiring (lane L7)", () => {
  const root = read("src/portals/student/screens/PaperResult.tsx")
  const body = read(`${DIR}/PaperResultBody.tsx`)

  it("gates the reveal on proof the mark is unseen", () => {
    expect(root).toContain("shouldReveal({ justMarked: !!live, seen: hasRevealed(attemptId), canRemember: canRememberReveal() })")
    expect(root).toContain("markRevealed(attemptId)")
    expect(body).toMatch(/\{revealing && isStudent \? <RevealOverlay/)
  })

  it("puts focus on the page heading once the overlay has closed", () => {
    expect(body).toContain("if (docked) headingRef.current?.focus()")
    expect(read(`${DIR}/ResultTitleRow.tsx`)).toContain("tabIndex={-1}")
  })

  it("keys the page by attempt, and the root by paper, so one paper's state never meets another's", () => {
    expect(root).toContain("<PaperResultScreen key={paperId} />")
    expect(root).toContain("key={query.data.attemptId}")
  })

  it("never shows confetti", () => {
    for (const file of ["RevealOverlay.tsx", "RevealFlight.tsx", "result.css"]) {
      expect(code(`${DIR}/${file}`).toLowerCase()).not.toContain("confetti")
    }
  })

  it("keeps one Binny on screen: the card Binny waits for the flight to leave", () => {
    // Both card Binnys (next step, full marks) wait.
    expect(body.split("showBinny={!revealing}")).toHaveLength(3)
  })

  it("asks the server, not a constant, for the challenge friction", () => {
    const model = code(`${DIR}/resultModel.ts`)
    expect(model).not.toMatch(/0\.7\b|\b70\b/)
    expect(model).toContain("q.confirmChallenge")
    expect(model).toContain("q.minReasonChars")
  })

  it("hides every on-screen action from print", () => {
    for (const file of ["ResultTitleRow.tsx", "WinRow.tsx", "NextStepCard.tsx", "DeletePaperButton.tsx", "HoldButton.tsx"]) {
      expect(read(`${DIR}/${file}`)).toContain('data-print="hide"')
    }
  })

  it("renders crop failures as absence", () => {
    const crop = read(`${DIR}/AnswerCrop.tsx`)
    expect(crop).toContain("if (!url) return null")
    expect(crop).toContain("onError={onDecodeError}")
    expect(crop).toContain("onDecodeError={crop.onDecodeError}")
  })

  it("lists the optional questions that do not count towards the paper total", () => {
    expect(body).toContain("result.questions.filter((question) => question.notCounted)")
    expect(body).toContain("{NOT_COUNTED_HEADING}")
    expect(body).toContain("{question.awardedMarks}/{question.maxMarks}")
    expect(read("src/lib/notCountedCopy.ts")).toContain("PENDING OWNER APPROVAL")
    expect(read("src/portals/teacher/papers/StudentPaper.tsx")).toContain("paperQuestionStatus(q).label")
    expect(read("src/portals/teacher/papers/papersViewModel.ts")).toContain("NOT_COUNTED_CHIP")
    expect(read("src/portals/teacher/papers/components/Heatmap.tsx")).toContain("c && !c.notCounted ? c.awarded : null")
  })

  it("keeps the parent view read-only", () => {
    expect(body).toContain('const isStudent = result.viewer === "student"')
    const parent = read("src/portals/parent/screens/ChildPaperResult.tsx")
    expect(parent).toContain("revealing={false}")
    expect(parent).not.toContain("deleteAttemptId")
    expect(parent).not.toContain("shareHandler")
  })
})
