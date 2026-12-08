/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type AnimationEvent as ReactAnimationEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react"
import { createPortal } from "react-dom"
import {
  ArrowClockwise,
  ImageBroken,
  MagnifyingGlassMinus,
  MagnifyingGlassPlus,
  X,
} from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { useDialogFocus } from "@/components/ui/use-dialog-focus"
import { useDialogHistory } from "@/lib/nav/useDialogHistory"
import { useOverlayPhase } from "@/lib/overlayPhase"
import { lockScroll } from "@/lib/scrollLock"
import {
  FIT,
  MAX_SCALE,
  MIN_SCALE,
  panBy,
  pinchTo,
  stepZoom,
  toggleZoom,
  wheelFactor,
  zoomAt,
  zoomPercent,
  type Point,
  type Size,
  type View,
} from "@/lib/pageZoom"
import { cn } from "@/lib/utils"

/*
 * The full-screen viewer for one scanned page: the whole page with the answer's box already
 * outlined by the server, which the reader can zoom into and move around.
 *
 * It is the dialog contract of `Modal` on a full-screen surface: the dialog role and label,
 * focus moved in and trapped, Escape and the browser's back button close it, the page behind
 * does not scroll, and focus goes back to whatever opened it. The image itself arrives as an
 * object URL the owner fetched (an `<img>` cannot send the bearer token), so this component
 * knows three states and nothing about where the page came from: loading, shown, failed.
 *
 * Zoom is by pinch (two pointers), wheel or trackpad pinch (at the cursor), the buttons, and
 * `+` `-` `0`; double tap or double click toggles; one pointer pans. The arithmetic is in
 * `lib/pageZoom`. Nothing animates but transform and opacity, and a reader who asked for
 * reduced motion gets no transitions at all.
 */

export interface PageViewerProps {
  open: boolean
  onClose: () => void
  /** The accessible name and the heading, e.g. "Whole page". */
  title: string
  /** Whose answer or which question, set in mono beside the title. */
  label?: string
  /** One short line under the title, e.g. "Your answer is outlined." */
  hint?: string
  /** The page as an object URL; `null` while it loads and after it failed. */
  src: string | null
  /** The fetch or the decode failed. With no `src`, `false` means it is still loading. */
  failed: boolean
  /** The image's alternative text. */
  alt: string
  onRetry: () => void
  /** Wire to the `<img>`'s decode failure so the owner can release the URL and say it failed. */
  onImageError: () => void
}

/** The distance one arrow-key press moves a zoomed page. */
const KEY_PAN_PX = 56
/** How far a pointer may travel and still be a tap, and how long a tap may last. */
const TAP_SLOP_PX = 8
const TAP_MS = 300
/** Two taps this close in time and place are a double tap. */
const DOUBLE_TAP_MS = 350
const DOUBLE_TAP_SLOP_PX = 28

/*
 * The zoom controls use `aria-disabled`, never `disabled`: a button that disables itself while it holds
 * focus (Fit after it is pressed, Zoom out at the minimum) drops focus to the body, and the keys that
 * close the viewer are heard on the dialog, not the body.
 */
const ICON_BUTTON =
  "grid size-11 place-items-center rounded-full text-on-surface transition-colors duration-150 hover:bg-surface-container active:bg-surface-container-high aria-disabled:opacity-35 aria-disabled:hover:bg-transparent aria-disabled:active:bg-transparent motion-reduce:transition-none"

const local = (event: { clientX: number; clientY: number }, rect: DOMRect): Point => ({
  x: event.clientX - rect.left - rect.width / 2,
  y: event.clientY - rect.top - rect.height / 2,
})
const midOf = (a: Point, b: Point): Point => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 })
const spreadOf = (a: Point, b: Point): number => Math.hypot(a.x - b.x, a.y - b.y)

type Gesture =
  | { kind: "pan"; start: View; from: Point }
  | { kind: "pinch"; start: View; mid: Point; distance: number }

export function PageViewer(props: PageViewerProps) {
  const { phase, onAnimationEnd } = useOverlayPhase(props.open)
  if (phase === "closed") return null
  return createPortal(
    <PageViewerDialog {...props} closing={phase === "closing"} onExited={onAnimationEnd} />,
    document.body,
  )
}

function PageViewerDialog({
  onClose,
  title,
  label,
  hint,
  src,
  failed,
  alt,
  onRetry,
  onImageError,
  closing,
  onExited,
}: PageViewerProps & { closing: boolean; onExited: () => void }) {
  const titleId = useId()
  const hintId = useId()
  const panelRef = useRef<HTMLDivElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const imgRef = useRef<HTMLImageElement>(null)

  // Only mounted while the viewer is up, so every open starts at fit with fresh gesture state.
  useDialogHistory({ open: true, dismissible: true, onClose })
  const trapFocus = useDialogFocus(panelRef, true)
  useEffect(() => lockScroll(), [])

  const [view, setView] = useState<View>(FIT)
  const viewRef = useRef<View>(FIT)
  // The buttons, keys and double tap glide; a finger, a wheel or a drag follows the input exactly.
  const [glide, setGlide] = useState(false)
  const commit = useCallback((next: View, glides: boolean) => {
    viewRef.current = next
    setGlide(glides)
    setView(next)
  }, [])

  const measure = useCallback((): { rect: DOMRect; viewport: Size; page: Size } | null => {
    const stage = stageRef.current
    const img = imgRef.current
    if (!stage || !img) return null
    const rect = stage.getBoundingClientRect()
    return {
      rect,
      viewport: { width: rect.width, height: rect.height },
      page: { width: img.offsetWidth, height: img.offsetHeight },
    }
  }, [])
  // Wheel and trackpad pinch zoom at the cursor. A native listener: React's `onWheel` is passive,
  // and the page must not scroll or the browser zoom while the cursor is over the viewer.
  useEffect(() => {
    const stage = stageRef.current
    if (!stage) return
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      const m = measure()
      if (!m) return
      const current = viewRef.current
      const factor = wheelFactor(event.deltaY, event.deltaMode, event.ctrlKey)
      commit(zoomAt(current, current.scale * factor, local(event, m.rect), m.viewport, m.page), false)
    }
    stage.addEventListener("wheel", onWheel, { passive: false })
    return () => stage.removeEventListener("wheel", onWheel)
  }, [measure, commit])

  // A different window size is a different fit: start over rather than guess where the reader was.
  useEffect(() => {
    const reset = () => commit(FIT, false)
    window.addEventListener("resize", reset)
    return () => window.removeEventListener("resize", reset)
  }, [commit])

  // A new page (a retry, another answer) starts at fit.
  useEffect(() => {
    commit(FIT, false)
  }, [src, commit])

  const step = (direction: 1 | -1) => {
    const m = measure()
    if (m) commit(stepZoom(viewRef.current, direction, { x: 0, y: 0 }, m.viewport, m.page), true)
  }
  const fit = () => commit(FIT, true)

  const pointers = useRef(new Map<number, Point>())
  const gesture = useRef<Gesture | null>(null)
  const press = useRef<{ at: number; point: Point; moved: boolean } | null>(null)
  const lastTap = useRef<{ at: number; point: Point } | null>(null)
  const [dragging, setDragging] = useState(false)

  const twoPointers = (): [Point, Point] | null => {
    const [a, b] = [...pointers.current.values()]
    return a && b ? [a, b] : null
  }

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!src || (event.pointerType === "mouse" && event.button !== 0)) return
    const m = measure()
    if (!m) return
    event.currentTarget.setPointerCapture(event.pointerId)
    const point = local(event, m.rect)
    pointers.current.set(event.pointerId, point)
    setGlide(false)
    const pair = twoPointers()
    if (pair) {
      gesture.current = {
        kind: "pinch",
        start: viewRef.current,
        mid: midOf(...pair),
        distance: spreadOf(...pair),
      }
      press.current = null
      lastTap.current = null
    } else {
      gesture.current = { kind: "pan", start: viewRef.current, from: point }
      press.current = { at: event.timeStamp, point, moved: false }
      setDragging(true)
    }
  }

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!pointers.current.has(event.pointerId)) return
    const m = measure()
    const g = gesture.current
    if (!m || !g) return
    const point = local(event, m.rect)
    pointers.current.set(event.pointerId, point)
    if (g.kind === "pinch") {
      const pair = twoPointers()
      if (pair)
        commit(pinchTo(g.start, g.mid, g.distance, midOf(...pair), spreadOf(...pair), m.viewport, m.page), false)
      return
    }
    if (press.current && Math.hypot(point.x - press.current.point.x, point.y - press.current.point.y) > TAP_SLOP_PX)
      press.current.moved = true
    commit(panBy(g.start, point.x - g.from.x, point.y - g.from.y, m.viewport, m.page), false)
  }

  const onPointerEnd = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!pointers.current.has(event.pointerId)) return
    const m = measure()
    const lifted = pointers.current.get(event.pointerId)
    pointers.current.delete(event.pointerId)
    if (pointers.current.size === 0) {
      gesture.current = null
      setDragging(false)
      const tap = press.current
      press.current = null
      if (event.type === "pointerup" && m && lifted && tap && !tap.moved && event.timeStamp - tap.at < TAP_MS) {
        const previous = lastTap.current
        if (
          previous &&
          event.timeStamp - previous.at < DOUBLE_TAP_MS &&
          Math.hypot(lifted.x - previous.point.x, lifted.y - previous.point.y) < DOUBLE_TAP_SLOP_PX
        ) {
          lastTap.current = null
          commit(toggleZoom(viewRef.current, lifted, m.viewport, m.page), true)
        } else {
          lastTap.current = { at: event.timeStamp, point: lifted }
        }
      }
      return
    }
    // One finger left of a pinch: carry on as a pan from where it is, with no jump.
    const [remaining] = [...pointers.current.values()]
    if (remaining) gesture.current = { kind: "pan", start: viewRef.current, from: remaining }
    press.current = null
  }

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation()
      onClose()
      return
    }
    if (event.key === "Tab") {
      trapFocus(event.nativeEvent)
      return
    }
    if (event.metaKey || event.ctrlKey || event.altKey || !src) return
    const pan = (dx: number, dy: number) => {
      const m = measure()
      if (m) commit(panBy(viewRef.current, dx, dy, m.viewport, m.page), true)
    }
    switch (event.key) {
      case "+":
      case "=":
        event.preventDefault()
        step(1)
        break
      case "-":
      case "_":
        event.preventDefault()
        step(-1)
        break
      case "0":
        event.preventDefault()
        fit()
        break
      case "ArrowLeft":
        event.preventDefault()
        pan(KEY_PAN_PX, 0)
        break
      case "ArrowRight":
        event.preventDefault()
        pan(-KEY_PAN_PX, 0)
        break
      case "ArrowUp":
        event.preventDefault()
        pan(0, KEY_PAN_PX)
        break
      case "ArrowDown":
        event.preventDefault()
        pan(0, -KEY_PAN_PX)
        break
    }
  }

  const loading = !src && !failed
  const zoomed = view.scale > MIN_SCALE

  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={hint ? hintId : undefined}
      tabIndex={-1}
      onKeyDown={onKeyDown}
      // `target === currentTarget`: a skeleton pulsing inside a closing viewer must not end the exit early.
      onAnimationEnd={
        closing
          ? (event: ReactAnimationEvent<HTMLDivElement>) => {
              if (event.target === event.currentTarget) onExited()
            }
          : undefined
      }
      className={cn(
        "fixed inset-0 z-modal flex flex-col bg-surface print:hidden",
        closing ? "lm-out" : "motion-safe:animate-[lm-in_var(--dur-base)_var(--ease-spring)_both]",
      )}
    >
      <header className="flex items-center gap-3 border-b border-outline-variant bg-surface px-4 pb-2.5 pt-[max(10px,env(safe-area-inset-top))] ps-[max(16px,env(safe-area-inset-left))] pe-[max(16px,env(safe-area-inset-right))]">
        <div className="min-w-0 flex-1">
          <h2 id={titleId} className="truncate text-base font-bold text-on-surface">
            {title}
            {label ? (
              <span dir="auto" className="ms-2 font-mono text-dense-sm font-semibold text-on-surface-variant">
                {label}
              </span>
            ) : null}
          </h2>
          {hint ? (
            <p id={hintId} className="truncate text-dense-sm text-on-surface-variant">
              {hint}
            </p>
          ) : null}
        </div>
        <Button data-autofocus variant="secondary" icon={<X size={16} weight="bold" />} onClick={onClose}>
          Close
        </Button>
      </header>

      <div className="relative min-h-0 flex-1 bg-surface-container-high">
        <div
          ref={stageRef}
          data-testid="page-viewer-stage"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
          // The stage stops above the zoom pill: its offset (the same `max(16px, inset)` the pill sits at)
          // plus the pill's 52px and 12px of air, so a home-indicator inset cannot squeeze the page onto it.
          className={cn(
            "absolute inset-x-0 top-0 bottom-[calc(max(16px,env(safe-area-inset-bottom))+64px)] grid touch-none select-none grid-cols-[minmax(0,1fr)] grid-rows-[minmax(0,1fr)] place-items-center overflow-hidden overscroll-contain p-3",
            src ? (dragging ? "cursor-grabbing" : zoomed ? "cursor-grab" : "cursor-zoom-in") : "",
          )}
        >
          {src ? (
            <img
              ref={imgRef}
              src={src}
              alt={alt}
              draggable={false}
              decoding="async"
              onError={onImageError}
              style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}
              className={cn(
                "max-h-full max-w-full rounded-sm bg-surface-container-lowest object-contain shadow-[0_0_0_1px_var(--color-outline)]",
                glide && "motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-out-soft",
              )}
            />
          ) : loading ? (
            <SkeletonBlock
              aria-label="Loading the page"
              className="aspect-[210/297] h-[78%] w-auto max-w-[88%] rounded-sm"
            />
          ) : (
            <div
              role="alert"
              className="grid max-w-[340px] justify-items-center gap-3 rounded-2xl bg-surface-container-lowest p-6 text-center shadow-[inset_0_0_0_1px_var(--color-outline)]"
            >
              <ImageBroken size={32} className="text-on-surface-variant" aria-hidden />
              <div className="grid gap-1">
                <p className="text-base font-bold text-on-surface">Couldn't load the page</p>
                <p className="text-sm text-on-surface-variant">Check your connection, then try again.</p>
              </div>
              <Button variant="primary" icon={<ArrowClockwise size={16} weight="bold" />} onClick={onRetry}>
                Try again
              </Button>
            </div>
          )}
        </div>

        {src ? (
          <div className="pointer-events-none absolute inset-x-0 bottom-[max(16px,env(safe-area-inset-bottom))] flex justify-center">
            <div
              role="group"
              aria-label="Zoom"
              className="pointer-events-auto inline-flex items-center gap-0.5 rounded-full bg-surface-container-lowest p-1 shadow-[var(--shadow-panel)]"
            >
              <button
                type="button"
                aria-label="Zoom out"
                aria-disabled={view.scale <= MIN_SCALE}
                onClick={() => view.scale > MIN_SCALE && step(-1)}
                className={ICON_BUTTON}
              >
                <MagnifyingGlassMinus size={20} aria-hidden />
              </button>
              <button
                type="button"
                aria-label={`Fit page to screen, now ${zoomPercent(view.scale)}%`}
                aria-disabled={!zoomed}
                onClick={() => zoomed && fit()}
                dir="ltr"
                className="min-h-11 min-w-14 rounded-full px-2 text-center font-mono text-dense font-semibold tabular-nums text-on-surface transition-colors duration-150 hover:bg-surface-container active:bg-surface-container-high aria-disabled:hover:bg-transparent aria-disabled:active:bg-transparent motion-reduce:transition-none"
              >
                {zoomPercent(view.scale)}%
              </button>
              <button
                type="button"
                aria-label="Zoom in"
                aria-disabled={view.scale >= MAX_SCALE}
                onClick={() => view.scale < MAX_SCALE && step(1)}
                className={ICON_BUTTON}
              >
                <MagnifyingGlassPlus size={20} aria-hidden />
              </button>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  )
}
