import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type RefObject } from "react"

/*
 * Drag a page to a new place in the order list. Always additive: every page also has Move earlier and
 * Move later buttons, so nothing here is the only way to reorder (a drag cannot be done from a keyboard).
 *
 * A mouse or pen grabs the grip and drags at once. A finger holds a row for a moment first: a quick
 * swipe stays a scroll. While a drag runs, the list follows the pointer to the page under it, and the
 * list scrolls itself when the pointer nears its top or bottom edge.
 */

/** How long a finger holds a row before the drag starts. */
export const HOLD_MS = 350
/** A finger that moves farther than this before the hold is done is scrolling, not holding. */
const HOLD_SLOP_PX = 8
/** A mouse or pen that moves farther than this from the grip starts the drag. */
const MOUSE_SLOP_PX = 4
const EDGE_PX = 64

export interface DragView {
  id: string
  /** Pointer position in the viewport. */
  x: number
  y: number
  /** Where the pointer sat inside the row when it was grabbed. */
  dx: number
  dy: number
  /** Width of the grabbed row, for the floating copy. */
  width: number
  /** 0-based place the page would land in if dropped now. */
  over: number
}

interface Press {
  id: string
  pointerId: number
  type: string
  startX: number
  startY: number
  x: number
  y: number
  fromGrip: boolean
  timer: ReturnType<typeof setTimeout> | null
  active: boolean
  row: HTMLElement
}

function scrollParent(el: HTMLElement | null): HTMLElement {
  for (let node = el?.parentElement ?? null; node; node = node.parentElement) {
    const overflow = getComputedStyle(node).overflowY
    if ((overflow === "auto" || overflow === "scroll") && node.scrollHeight > node.clientHeight) return node
  }
  return (document.scrollingElement as HTMLElement | null) ?? document.documentElement
}

export function usePageDrag({ listRef, disabled, onMove, onCancel }: {
  listRef: RefObject<HTMLElement | null>
  disabled: boolean
  onMove: (id: string, to: number) => void
  /** The drag ended without a move (dropped where it started, or Escape). */
  onCancel?: () => void
}) {
  const [view, setView] = useState<DragView | null>(null)
  const press = useRef<Press | null>(null)
  const suppressClick = useRef(false)
  const moveRef = useRef(onMove)
  moveRef.current = onMove
  const cancelRef = useRef(onCancel)
  cancelRef.current = onCancel
  const raf = useRef(0)

  const finish = useCallback((drop: boolean) => {
    const p = press.current
    press.current = null
    if (!p) return
    if (p.timer) clearTimeout(p.timer)
    cancelAnimationFrame(raf.current)
    if (!p.active) return
    suppressClick.current = true
    const over = overIndex(p.x, p.y, listRef.current)
    const from = Number(p.row.dataset.slot)
    setView(null)
    if (drop && over !== null && over !== from) moveRef.current(p.id, over)
    else cancelRef.current?.()
  }, [listRef])

  const begin = useCallback((p: Press) => {
    p.active = true
    const box = p.row.getBoundingClientRect()
    setView({ id: p.id, x: p.x, y: p.y, dx: p.startX - box.left, dy: p.startY - box.top, width: box.width, over: Number(p.row.dataset.slot) })
    const tick = () => {
      const cur = press.current
      if (!cur?.active) return
      const scroller = scrollParent(listRef.current)
      const rect = scroller === document.scrollingElement || scroller === document.documentElement ? { top: 0, bottom: window.innerHeight } : scroller.getBoundingClientRect()
      if (cur.y < rect.top + EDGE_PX) scroller.scrollBy(0, -Math.ceil((rect.top + EDGE_PX - cur.y) / 6))
      else if (cur.y > rect.bottom - EDGE_PX) scroller.scrollBy(0, Math.ceil((cur.y - (rect.bottom - EDGE_PX)) / 6))
      raf.current = requestAnimationFrame(tick)
    }
    raf.current = requestAnimationFrame(tick)
  }, [listRef])

  // While dragging, a finger must not also scroll the page. The listener is there before any touch starts: a
  // browser only waits for a handler that already exists when the finger lands, or it scrolls without asking.
  useEffect(() => {
    if (disabled) return
    const stop = (e: TouchEvent) => { if (press.current?.active && e.cancelable) e.preventDefault() }
    window.addEventListener("touchmove", stop, { passive: false })
    return () => window.removeEventListener("touchmove", stop)
  }, [disabled])

  // Escape lets go.
  const dragging = view !== null
  useEffect(() => {
    if (!dragging) return
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") finish(false) }
    window.addEventListener("keydown", key)
    return () => window.removeEventListener("keydown", key)
  }, [dragging, finish])

  useEffect(() => () => finish(false), [finish])

  const down = useCallback((e: ReactPointerEvent<HTMLElement>, id: string) => {
    if (disabled || e.button > 0 || press.current) return
    const touch = e.pointerType === "touch"
    const fromGrip = (e.target as Element).closest("[data-grip]") !== null
    // A mouse or pen drags from the grip only, so the buttons on a row stay buttons.
    if (!touch && !fromGrip) return
    const row = e.currentTarget
    const p: Press = { id, pointerId: e.pointerId, type: e.pointerType, startX: e.clientX, startY: e.clientY, x: e.clientX, y: e.clientY, fromGrip, timer: null, active: false, row }
    if (touch) p.timer = setTimeout(() => { if (press.current === p) begin(p) }, HOLD_MS)
    press.current = p
    suppressClick.current = false
    if (!touch) row.setPointerCapture?.(e.pointerId)
  }, [begin, disabled])

  const move = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    const p = press.current
    if (!p || p.pointerId !== e.pointerId) return
    p.x = e.clientX
    p.y = e.clientY
    const away = Math.hypot(p.x - p.startX, p.y - p.startY)
    if (!p.active) {
      if (p.type === "touch" ? away > HOLD_SLOP_PX : away > MOUSE_SLOP_PX) {
        if (p.type === "touch") { if (p.timer) clearTimeout(p.timer); press.current = null } else begin(p)
      }
      return
    }
    setView((v) => (v ? { ...v, x: p.x, y: p.y, over: overIndex(p.x, p.y, listRef.current) ?? v.over } : v))
  }, [begin, listRef])

  const up = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    if (press.current?.pointerId === e.pointerId) finish(true)
  }, [finish])
  const cancel = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    if (press.current?.pointerId === e.pointerId) finish(false)
  }, [finish])

  /** Handlers for one row. */
  const bind = (id: string) => ({
    onPointerDown: (e: ReactPointerEvent<HTMLElement>) => down(e, id),
    onPointerMove: move,
    onPointerUp: up,
    onPointerCancel: cancel,
    // A long press on a phone also asks for a context menu; the hold is a drag, so there is none.
    onContextMenu: (e: { preventDefault: () => void }) => { if (press.current?.type === "touch" || view) e.preventDefault() },
    // The click the browser sends after a drag ends must not open Fix crop.
    onClickCapture: (e: { preventDefault: () => void; stopPropagation: () => void }) => {
      if (!suppressClick.current) return
      suppressClick.current = false
      e.preventDefault()
      e.stopPropagation()
    },
  })

  return { view, bind }
}

/** The 0-based slot of the row under a point, or null when it is over none. */
function overIndex(x: number, y: number, list: HTMLElement | null): number | null {
  const el = document.elementFromPoint(x, y)?.closest<HTMLElement>("[data-slot]")
  if (el && list?.contains(el)) return Number(el.dataset.slot)
  if (!list) return null
  // Past the first or last row: the nearest end.
  const rows = list.querySelectorAll<HTMLElement>("[data-slot]")
  if (rows.length === 0) return null
  const first = rows[0].getBoundingClientRect()
  const last = rows[rows.length - 1].getBoundingClientRect()
  if (y < first.top) return 0
  if (y > last.bottom) return rows.length - 1
  return null
}
