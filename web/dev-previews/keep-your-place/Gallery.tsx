import { useEffect, useReducer, useState, type ReactNode } from "react"
import { CheckPaper } from "@/components/scan/CheckPaper"
import { PagesReview } from "@/components/scan/PagesReview"
import type { PaperPickerProps } from "@/components/scan/PaperPicker"
import { captureReducer, initialCapture, type CapturedPage, type CaptureState } from "@/lib/scan/captureModel"
import { installPageNumberReader } from "@/lib/scan/pageNumbers"
import type { DetectResult, PaperFound } from "@/lib/markingTypes"
import { ApiError } from "@/lib/api"

/*
 * Dev-only gallery of every state of the keep-your-place scan screens: the order step (Check the order)
 * and the check screen (Check your paper, with the paper picker in place). Each <Frame id> is a screenshot
 * target: `keep-your-place.html#<id>`, `?theme=dark` for the dark theme. Every frame is the real component
 * on real reducers, so arrows, drag and the picker all work.
 */

// The sort copy of the first-time tip is only promised when a reader for the printed numbers exists.
installPageNumberReader(async () => ({}))

type Theme = "light" | "dark"
const FREEZE_CSS = "*,*::before,*::after{animation:none!important;transition:none!important}"
const noop = (): void => undefined

function initialTheme(): Theme {
  return new URLSearchParams(location.search).get("theme") === "dark" ? "dark" : "light"
}

/* ── A believable photo of an exam page, drawn as an SVG ──────────────────── */
const LINES: Record<number, string[]> = {
  1: ["v = d ÷ t", "= 120 ÷ 8", "= 15 m/s"], 2: ["F = m × a", "10 = 4 × a", "a = 2.5 m/s²"], 3: ["P = V × I", "= 12 × 0.5", "= 6 W"],
  4: ["E = ½mv²", "= 0.5×3×16", "= 24 J"], 5: ["ρ = m ÷ V", "= 540 ÷ 200", "= 2.7 g/cm³"], 6: ["λ = v ÷ f", "= 340 ÷ 170", "= 2 m"],
  7: ["p = F ÷ A", "= 600 ÷ 0.3", "= 2000 Pa"], 8: ["Q = m c ΔT", "= 2×4200×5", "= 42 kJ"], 9: ["R = V ÷ I", "= 6 ÷ 0.3", "= 20 Ω"],
  10: ["T = 1 ÷ f", "= 1 ÷ 50", "= 0.02 s"],
}
const FIG: Record<number, string> = {
  2: '<path d="M16 104V70M16 104H102" stroke="#5b5b58" stroke-width=".9"/><path d="M16 100 38 91 60 84 82 76 100 72" stroke="#2a3f6b" stroke-width="1.2" fill="none"/>',
  3: '<rect x="20" y="72" width="76" height="30" fill="none" stroke="#5b5b58" stroke-width=".9"/><path d="M44 72h6l1.5-4 3 8 3-8 3 8 1.5-4h6" stroke="#2a3f6b" stroke-width="1" fill="none"/>',
  5: '<rect x="16" y="70" width="84" height="32" fill="none" stroke="#5b5b58" stroke-width=".8"/><path d="M16 80h84M16 91h84M44 70v32M72 70v32" stroke="#8d8d89" stroke-width=".6"/>',
  6: '<path d="M16 88c7-16 14-16 21 0s14 16 21 0 14-16 21 0 14 16 21 0" fill="none" stroke="#2a3f6b" stroke-width="1.2"/>',
  8: '<path d="M16 104V70M16 104H102" stroke="#5b5b58" stroke-width=".9"/><path d="M16 98 38 94 60 86 82 80 100 70" stroke="#2a3f6b" stroke-width="1.2" fill="none"/>',
  9: '<rect x="20" y="72" width="76" height="30" fill="none" stroke="#5b5b58" stroke-width=".9"/><path d="M44 72h6l1.5-4 3 8 3-8 3 8 1.5-4h6" stroke="#2a3f6b" stroke-width="1" fill="none"/>',
}
const cache = new Map<string, string>()
function art(n: number, hidden = false): string {
  const key = `${n}${hidden ? "h" : ""}`
  const hit = cache.get(key)
  if (hit) return hit
  const lines = (LINES[n] ?? LINES[1]).map((t, i) => `<text x="12" y="${(FIG[n] ? 54 : 56) + i * 10}" font-size="9.5" fill="#2a3f6b" font-family="Georgia,serif" font-style="italic">${t}</text>`).join("")
  const rules = [37, 47, 57, 67].map((y) => `<path d="M10 ${y}H110" stroke="#d9e2ef" stroke-width=".6"/>`).join("")
  const typeset = `<rect x="22" y="21" width="${70 + (n % 3) * 8}" height="2.2" rx="1" fill="#cfcfca"/><rect x="22" y="26" width="${54 + (n % 4) * 9}" height="2.2" rx="1" fill="#cfcfca"/>`
  const foot = hidden
    ? '<g transform="rotate(-6 96 150)"><ellipse cx="96" cy="152" rx="30" ry="15" fill="#c9a98f"/><ellipse cx="96" cy="150" rx="26" ry="11" fill="#d8bba2"/></g><rect x="0" y="136" width="120" height="24" fill="#000" opacity=".16"/>'
    : `<text x="60" y="153" font-size="7" text-anchor="middle" fill="#7d7d79" font-family="monospace" font-weight="600">${n}</text>`
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 160"><rect width="120" height="160" fill="#fbfbf8"/><text x="8" y="11" font-size="4.6" fill="#8b8b86" font-family="monospace">0625/42/M/J/23</text><text x="10" y="27" font-size="9" font-weight="700" fill="#2c2c2a" font-family="sans-serif">${n}</text>${typeset}${rules}${lines}${FIG[n] ?? ""}${foot}</svg>`
  const uri = `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`
  cache.set(key, uri)
  return uri
}

const mkPage = (n: number, printed: number | null | undefined, over: Partial<CapturedPage> = {}): CapturedPage => ({
  id: `p${n}`, url: art(n, printed === null), originalUrl: art(n), sourceWidth: 120, sourceHeight: 160, quad: null, issue: null, edge: null, crop: null, printed, ...over,
})

/** Pages scanned in this order (each number is the page's printed number, 0 = unreadable), read and sorted like the real flow does. */
function scanned(order: number[], opts: { sort?: boolean; read?: boolean; baseline?: number } = {}): CaptureState {
  let s = initialCapture
  for (const n of order) s = captureReducer(s, { type: "captured", page: mkPage(n === 0 ? 8 : n, undefined) })
  if (opts.baseline) s = { ...s, baseline: s.pages.slice(0, opts.baseline).map((p) => p.id) }
  if (opts.read !== false) {
    s = captureReducer(s, { type: "numbers", read: Object.fromEntries(order.map((n) => [`p${n === 0 ? 8 : n}`, n === 0 ? null : n])) })
    if (opts.sort !== false) s = captureReducer(s, { type: "sort" })
  }
  return s
}

const PAPER: PaperFound = { subjectCode: "0625", subjectName: "Physics", paperNumber: 4, variant: 2, sessionMonth: "May/June", sessionYear: 2023, code: "0625/42", expectedPages: 9 }
const DETECT: DetectResult = { paper: PAPER, schemeSource: "official" }
const SUBJECTS = [
  { code: "0625", name: "Physics", papers: [1, 2, 3, 4, 5, 6].map((number) => ({ number })) },
  { code: "0620", name: "Chemistry", papers: [1, 2, 3, 4, 5, 6].map((number) => ({ number })) },
  { code: "0580", name: "Mathematics", papers: [1, 2, 3, 4].map((number) => ({ number })) },
]

function Frame({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section id={id} className="scroll-mt-16 border-b border-outline-variant">
      <h2 className="bg-surface-container px-4 py-2 font-mono text-xs font-semibold text-on-surface-variant">{`${id} · ${title}`}</h2>
      <div className="bg-surface">{children}</div>
    </section>
  )
}

/** The order step on its own reducer, so the arrows, the sort and the picker of a number all work. */
function Order({ init, pending = false, expectedPages = null, tip = null, extra }: { init: CaptureState; pending?: boolean; expectedPages?: number | null; tip?: { role: "student" | "teacher" } | null; extra?: (s: CaptureState) => CaptureState }) {
  const [capture, dispatch] = useReducer(captureReducer, extra ? extra(init) : init)
  const [showTip, setShowTip] = useState(true)
  return (
    <PagesReview
      capture={capture}
      pending={pending}
      expectedPages={expectedPages}
      tip={tip && showTip ? { role: tip.role, onDone: () => setShowTip(false) } : null}
      onBack={noop}
      onEdit={noop}
      onRemove={(id) => dispatch({ type: "remove", id })}
      onAddPage={noop}
      onNext={noop}
      onMove={(id, to) => dispatch({ type: "move", id, to })}
      onSort={() => dispatch({ type: "sort" })}
      onUnsort={() => dispatch({ type: "unsort" })}
      onPlace={(id, page) => dispatch({ type: "place", id, page })}
    />
  )
}

type CheckOver = Omit<Partial<Parameters<typeof CheckPaper>[0]>, "thumbs" | "detect">
function Check({ detect = DETECT, fresh = [], thumbs = 9, picking = false, subjects = SUBJECTS, loading = false, error = null, ...over }: CheckOver & { detect?: DetectResult; thumbs?: number; picking?: boolean; subjects?: typeof SUBJECTS; loading?: boolean; error?: string | null }) {
  const [paper, setPaper] = useState<DetectResult>(detect)
  const [open, setOpen] = useState(picking)
  const [flash, setFlash] = useState(0)
  const pages = Array.from({ length: thumbs }, (_, i) => art(i + 1))
  const picker: PaperPickerProps | null = open
    ? {
        subjects, loading, error, pending: false,
        initial: paper.paper ? { subjectCode: paper.paper.subjectCode, paperNumber: paper.paper.paperNumber, variant: paper.paper.variant, sessionMonth: "May/June", sessionYear: paper.paper.sessionYear } : null,
        onChosen: (c) => {
          const s = subjects.find((x) => x.code === c.subjectCode)
          setPaper({ ...paper, paper: { ...PAPER, subjectCode: c.subjectCode, subjectName: s?.name ?? null, paperNumber: c.paperNumber, variant: c.variant, sessionYear: c.sessionYear, code: `${c.subjectCode}/${c.paperNumber}${c.variant}` } })
          setOpen(false)
          setFlash((n) => n + 1)
        },
        onCancel: () => setOpen(false),
        onRetry: noop,
      }
    : null
  return (
    <CheckPaper
      detect={paper} detecting={false} detectFailed={false} pageCount={thumbs} thumbs={pages} fresh={fresh} paperFlash={flash} picker={picker}
      emailVerified starting={false} schemePending={false} onRetryDetect={noop} onConfirm={noop} onChange={() => setOpen(true)}
      onUploadScheme={noop} onReviewOrder={noop} onBack={noop} onDownload={noop} {...over}
    />
  )
}

export function Gallery() {
  const [theme, setTheme] = useState<Theme>(initialTheme)
  const [frozen, setFrozen] = useState(false)
  useEffect(() => { document.documentElement.dataset.theme = theme }, [theme])
  useEffect(() => {
    if (!frozen) return
    const style = document.createElement("style")
    style.dataset.gallery = "freeze"
    style.textContent = FREEZE_CSS
    document.head.append(style)
    return () => style.remove()
  }, [frozen])
  const btn = "min-h-9 rounded-button px-3 text-sm font-bold aria-pressed:bg-primary aria-pressed:text-on-primary"
  return (
    <div className="min-h-dvh bg-surface text-on-surface">
      <header className="sticky top-0 z-50 flex flex-wrap items-center gap-2 bg-surface-container-lowest px-4 py-2 shadow-panel">
        <h1 className="text-md font-extrabold">Keep your place</h1>
        <button type="button" className={btn} aria-pressed={theme === "light"} onClick={() => setTheme("light")}>Light</button>
        <button type="button" className={btn} aria-pressed={theme === "dark"} onClick={() => setTheme("dark")}>Dark</button>
        <button type="button" className={btn} aria-pressed={frozen} onClick={() => setFrozen((f) => !f)}>Freeze motion</button>
      </header>

      <Frame id="order" title="Check the order · a page moved up">
        <Order init={scanned([1, 2, 3, 4, 6, 7, 5, 8, 9], { baseline: 6 })} />
      </Frame>
      <Frame id="order-unclear" title="Check the order · a number that could not be read">
        <Order init={scanned([1, 2, 3, 4, 6, 7, 5, 0])} />
      </Frame>
      <Frame id="order-first" title="Check the order · first time adding pages (student)">
        <Order init={scanned([1, 3, 2])} expectedPages={10} tip={{ role: "student" }} />
      </Frame>
      <Frame id="order-first-teacher" title="Check the order · first time adding pages (teacher)">
        <Order init={scanned([1, 2, 3, 4])} tip={{ role: "teacher" }} />
      </Frame>
      <Frame id="order-plain" title="Check the order · no reader for the numbers: a plain list">
        <Order init={scanned([1, 2, 3, 4, 5], { read: false })} />
      </Frame>
      <Frame id="order-problem" title="Check the order · a blurry page">
        <Order init={scanned([1, 2, 3, 4, 5], { read: false })} extra={(s) => ({ ...s, pages: s.pages.map((p, i) => (i === 2 ? { ...p, issue: "blurry" as const } : p)) })} />
      </Frame>
      <Frame id="order-busy" title="Check the order · sending">
        <Order init={scanned([1, 2, 3, 4, 6, 7, 5, 8, 9])} pending />
      </Frame>

      <Frame id="check-new" title="Check your paper · three pages added">
        <Check fresh={[5, 8, 9]} />
      </Frame>
      <Frame id="check" title="Check your paper · nothing added">
        <Check />
      </Frame>
      <Frame id="check-missing" title="Check your paper · pages missing">
        <Check thumbs={6} />
      </Frame>
      <Frame id="check-noscheme" title="Check your paper · no mark scheme">
        <Check detect={{ paper: PAPER, schemeSource: "none" }} fresh={[5]} />
      </Frame>
      <Frame id="check-detecting" title="Check your paper · finding the paper">
        <Check detect={{ paper: null, schemeSource: "unknown" }} detecting />
      </Frame>
      <Frame id="check-failed" title="Check your paper · could not check">
        <Check detect={{ paper: null, schemeSource: "unknown" }} detectFailed />
      </Frame>
      <Frame id="check-blocked" title="Check your paper · cannot pay">
        <Check detect={{ paper: null, schemeSource: "unknown" }} detectFailed detectError={new ApiError(402, "402", undefined, undefined, { error: "usage_blocked", reason: "insufficient_credits", estimate: [40, 120] })} />
      </Frame>
      <Frame id="check-picker" title="Change paper · the card opens into the picker">
        <Check picking fresh={[5, 8, 9]} />
      </Frame>
      <Frame id="check-picker-loading" title="Change paper · loading the subjects">
        <Check picking loading subjects={[]} />
      </Frame>
      <Frame id="check-picker-empty" title="Change paper · no subject list">
        <Check picking subjects={[]} />
      </Frame>
      <Frame id="check-picker-error" title="Change paper · the choice was refused">
        <Check picking error="That paper isn’t on our list." />
      </Frame>
    </div>
  )
}
