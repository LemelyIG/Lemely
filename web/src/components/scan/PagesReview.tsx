/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import { problemAction } from "@/lib/scan/stepRules"
import { canSendPages, firstProblem, type CaptureState } from "@/lib/scan/captureModel"
import { issueLine, numbersRead, orderCounts, orderFacts, orderSub, statusLine } from "@/lib/scan/pageOrder"
import { usePageDrag } from "@/lib/scan/usePageDrag"
import { AppBar } from "./AppBar"
import { InlineAlert } from "./InlineAlert"
import { downloadUrl } from "./downloadBlob"
import { AddPagesTip, OrderSummary, WhichPage } from "./OrderNotes"
import { GhostRow, OrderRow } from "./OrderRow"
import { Icon } from "./scanIcons"
import { PHONE_PAGE_HEIGHT, btnPrimary, btnTonal, iconLight } from "./styles"

/** Focus target after a pick lands here (CorrectPaper). */
export const PAGES_GRID_ID = "scan-pages-grid"

/** How many "not added yet" rows follow the Add page row while the paper still lacks pages. */
const LATER_ROWS = 2

/**
 * "Check the order": the captured pages as a list the student puts right, the first problem with a one-tap fix,
 * and the way on. A page moves by dragging it or with its Move earlier and Move later buttons. On a wide screen
 * the page picked in the list is shown large beside it.
 */
export function PagesReview({ capture, onBack, onEdit, onRemove, onAddPage, onNext, onMove, onSort, onUnsort, onPlace, nextLabel = "Looks right", pending = false, expectedPages = null, tip = null }: {
  capture: CaptureState
  onBack: () => void
  onEdit: (pageId: string) => void
  /** Drop a page that cannot be retaken (a blurry one, on a device with no camera). */
  onRemove: (pageId: string) => void
  onAddPage: () => void
  onNext: () => void
  /** Move a page to a 0-based place. */
  onMove: (pageId: string, to: number) => void
  onSort: () => void
  onUnsort: () => void
  /** Say which page (1-based) a page with an unreadable number is. */
  onPlace: (pageId: string, page: number) => void
  nextLabel?: string
  /** A send is under way: the pages are being put into one file and uploaded, so nothing here may change or send again. */
  pending?: boolean
  /** How many pages the paper has, once known: the bar says "3 of 10 pages" and the list leaves room for the rest. */
  expectedPages?: number | null
  /** The first-time tip about adding pages; null when it is not due. */
  tip?: { role: "student" | "teacher"; onDone: () => void } | null
}) {
  const problem = firstProblem(capture)
  const touch = useCameraAllowed()
  const fix = problem ? problemAction(problem, touch) : null
  const [pdfError, setPdfError] = useState<string | null>(null)
  const [said, setSaid] = useState("")
  const [placed, setPlaced] = useState<number | null>(null)
  const [picked, setPicked] = useState<string | null>(null)
  const n = capture.pages.length
  const facts = orderFacts(capture)
  const counts = orderCounts(facts)
  const unclear = facts.find((f) => f.unclear)
  const selected = facts.find((f) => f.id === picked) ?? unclear ?? facts.find((f) => f.byYou || f.from > 0) ?? facts[0]
  const selectedPage = selected ? capture.pages.find((p) => p.id === selected.id) : undefined
  const read = numbersRead(capture)
  const panelStatus = selected && selectedPage ? issueLine(selectedPage) ?? statusLine(selected, read) : ""
  const missing = expectedPages !== null && n < expectedPages ? expectedPages - n : 0

  const assembling = useRef(false)
  const list = useRef<HTMLUListElement>(null)
  const focusAfter = useRef<{ id: string; dir: "earlier" | "later" } | null>(null)

  async function downloadPdf() {
    if (assembling.current) return
    assembling.current = true
    setPdfError(null)
    try {
      const { assemblePagesToPdf } = await import("@/lib/pdf/assemblePages")
      const blobs = await Promise.all(capture.pages.map((p) => fetch(p.url).then((r) => r.blob())))
      const file = await assemblePagesToPdf(blobs, { filename: "scan.pdf" })
      downloadUrl(URL.createObjectURL(file), "scan.pdf")
    } catch {
      setPdfError("Could not put your pages into one PDF. Try again, or remove the last page.")
    } finally {
      assembling.current = false
    }
  }

  function move(id: string, to: number, how: "button" | "drag") {
    const from = capture.pages.findIndex((p) => p.id === id)
    const target = Math.max(0, Math.min(n - 1, to))
    if (from === -1 || from === target) return
    setPlaced(null)
    setSaid(`Page ${from + 1} moved ${target < from ? "up" : "down"} to place ${target + 1}.`)
    if (how === "button") focusAfter.current = { id, dir: target < from ? "earlier" : "later" }
    onMove(id, target)
  }

  // A button that has just moved a page to the first or last place goes dead: focus goes to the arrow that still works.
  useEffect(() => {
    const f = focusAfter.current
    if (!f) return
    focusAfter.current = null
    const row = list.current?.querySelector(`[data-page="${CSS.escape(f.id)}"]`)
    const same = row?.querySelector<HTMLButtonElement>(`[data-move="${f.dir}"]`)
    const other = row?.querySelector<HTMLButtonElement>(`[data-move="${f.dir === "earlier" ? "later" : "earlier"}"]`)
    ;(same && !same.disabled ? same : other)?.focus({ preventScroll: true })
  }, [capture.pages])

  const drag = usePageDrag({ listRef: list, disabled: pending, onMove: (id, to) => move(id, to, "drag") })
  const lifted = drag.view ? capture.pages.find((p) => p.id === drag.view?.id) : undefined
  const liftedFact = drag.view ? facts.find((f) => f.id === drag.view?.id) : undefined

  return (
    <div className={`flex flex-col bg-surface ${PHONE_PAGE_HEIGHT}`}>
      <AppBar
        title="Check the order"
        sub={orderSub(n, expectedPages)}
        onBack={onBack}
        onDownload={n > 0 ? () => void downloadPdf() : undefined}
        disabled={pending}
        actions={
          <button type="button" className={`${iconLight} tablet:hidden`} aria-label="Add another page" onClick={onAddPage} disabled={pending}>
            <Icon.Plus />
          </button>
        }
      />
      <div className="flex-1 overflow-auto px-4 pb-2 pt-1">
        <div className="mx-auto grid w-full max-w-140 gap-4 tablet:max-w-none tablet:grid-cols-[minmax(0,1fr)_320px] tablet:items-start tablet:gap-9 tablet:pb-7">
          <div className="grid min-w-0 content-start gap-4">
            {problem && fix ? (
              <InlineAlert action={pending ? undefined : { label: fix.label, onClick: () => (fix.kind === "remove" ? onRemove : onEdit)(problem.pageId) }}>
                {problem.message}
              </InlineAlert>
            ) : null}
            {pdfError ? <InlineAlert>{pdfError}</InlineAlert> : null}
            {tip ? <AddPagesTip role={tip.role} onDone={tip.onDone} /> : null}
            {read ? (
              <OrderSummary facts={facts} sorted={capture.sorted === true} pending={pending} onUndo={() => { setPlaced(null); onUnsort() }} onSortAgain={() => { setPlaced(null); onSort() }} />
            ) : (
              <p className="text-dense font-medium text-on-surface-variant">Drag a page, or use the arrows, to put it in place.</p>
            )}
            {unclear ? (
              <WhichPage
                page={capture.pages.find((p) => p.id === unclear.id) ?? capture.pages[0]}
                unclearCount={counts.unclear}
                total={n}
                pending={pending}
                onPlace={(page) => {
                  // The calm note that replaces this question is itself a status region: it announces the placing.
                  setPlaced(page)
                  onPlace(unclear.id, page)
                }}
              />
            ) : placed !== null ? (
              <InlineAlert tone="info" sub="You can still drag it.">{`Placed as page ${placed}.`}</InlineAlert>
            ) : null}
            <ul id={PAGES_GRID_ID} ref={list} tabIndex={-1} className="grid outline-none" aria-label="Pages in order">
              {capture.pages.map((page, i) => (
                <OrderRow
                  key={page.id}
                  page={page}
                  fact={facts[i]}
                  read={read}
                  count={n}
                  selected={selected?.id === page.id}
                  over={drag.view !== null && drag.view.over === i && drag.view.id !== page.id}
                  lifted={drag.view?.id === page.id}
                  pending={pending}
                  bind={drag.bind(page.id)}
                  onSelect={() => setPicked(page.id)}
                  onEdit={() => onEdit(page.id)}
                  onMove={(to) => move(page.id, to, "button")}
                />
              ))}
              <GhostRow number={n + 1} onAdd={onAddPage} pending={pending} wideOnly={missing === 0} />
              {Array.from({ length: Math.min(LATER_ROWS, Math.max(0, missing - 1)) }, (_, k) => <GhostRow key={k} number={n + 2 + k} later />)}
            </ul>
            {missing > 0 ? (
              <p className="text-sm font-medium text-on-surface-variant"><b className="text-on-surface">{`${missing} ${missing === 1 ? "page" : "pages"} to go.`}</b> Add them in any order.</p>
            ) : null}
          </div>
          {selected && selectedPage ? (
            <aside aria-label="Selected page" className="sticky top-0 hidden content-start gap-3.5 rounded-card bg-surface-container-lowest p-4.5 shadow-panel tablet:grid">
              <button type="button" onClick={() => onEdit(selectedPage.id)} disabled={pending} aria-label={`Fix crop, page ${selected.place}`} className="mx-auto aspect-3/4 w-full max-w-58 overflow-hidden rounded-md bg-surface ring-1 ring-inset ring-outline">
                <img src={selectedPage.url} alt="" className="size-full object-cover object-top" />
              </button>
              <h2 className="text-xl font-extrabold">Page {selected.place}</h2>
              <dl className="grid text-sm font-semibold">
                {selected.printed !== undefined ? (
                  <div className="flex min-h-11 items-center justify-between shadow-[inset_0_-1px_0_var(--color-outline-variant)]">
                    <dt>Printed number</dt>
                    <dd className={`font-mono ${selected.unclear ? "text-error" : ""}`}>{selected.unclear ? "?" : selected.printed}</dd>
                  </div>
                ) : null}
                {panelStatus ? (
                  <div className="flex min-h-11 items-center justify-between">
                    <dt>Status</dt>
                    <dd className="font-bold">{panelStatus}</dd>
                  </div>
                ) : null}
              </dl>
              <div className="grid grid-cols-2 gap-2">
                <button type="button" data-move="earlier" className={`${btnTonal} whitespace-nowrap px-2.5`} disabled={pending || selected.place === 1} onClick={() => move(selected.id, selected.place - 2, "button")}><Icon.Up />Move earlier</button>
                <button type="button" data-move="later" className={`${btnTonal} whitespace-nowrap px-2.5`} disabled={pending || selected.place === n} onClick={() => move(selected.id, selected.place, "button")}>Move later<Icon.Down /></button>
              </div>
              <button type="button" className={btnPrimary} onClick={onNext} disabled={pending || !canSendPages(capture)}>{nextLabel}</button>
            </aside>
          ) : null}
        </div>
      </div>
      <div className="grid gap-2 bg-surface px-4 pb-[26px] pt-3 shadow-[0_-12px_14px_-10px_var(--color-surface)] tablet:hidden">
        <button type="button" className={btnPrimary} onClick={onNext} disabled={pending || !canSendPages(capture)}>{nextLabel}</button>
      </div>
      <p className="sr-only" role="status" aria-live="polite">{said}</p>
      {drag.view && lifted && liftedFact ? (
        <div aria-hidden="true" className="pointer-events-none fixed z-modal grid grid-cols-[46px_minmax(0,1fr)] items-center gap-3 rounded-inner bg-surface-container-lowest p-1.5 shadow-hover ring-2 ring-primary" style={{ left: drag.view.x - drag.view.dx, top: drag.view.y - drag.view.dy, width: drag.view.width, rotate: "-1.5deg" }}>
          <img src={lifted.url} alt="" className="aspect-3/4 w-11.5 rounded-md object-cover object-top" />
          <b className="text-md font-bold">Page {liftedFact.place}</b>
        </div>
      ) : null}
    </div>
  )
}
