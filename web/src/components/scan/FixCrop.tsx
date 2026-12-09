/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState, type PointerEvent as RPointerEvent } from "react"
import type { PageCrop } from "@/lib/markingTypes"
import { encodeWithinBudget } from "@/lib/scan/captureFrame"
import type { CapturedPage } from "@/lib/scan/captureModel"
import { CORNER_LABELS, nextRotation, toPageCrop, type Corners } from "@/lib/scan/cropMath"
import { containedRect, cornersToStage, imageBox, initialFractions, moveFraction, nudgeFraction, type Fractions } from "@/lib/scan/cropStage"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import type { Quad } from "@/lib/scanner"
import { InlineAlert } from "./InlineAlert"
import { OverlayPortal } from "./OverlayPortal"
import { Icon } from "./scanIcons"
import { iconDark, SAFE_BOTTOM_BAR, SAFE_TOP_BAR } from "./styles"

const TOOL = "grid min-h-[52px] min-w-11 content-center justify-items-center gap-1 rounded-button text-xs font-semibold text-inverse-on-surface transition-colors hover:bg-white/10 active:bg-white/15"

/** "Fix crop": drag or arrow-key the four corners over the original photo, turn it, save, retake or delete. */
export function FixCrop({ page, pageNo, onSave, onRetake, onDelete, onBack }: {
  page: CapturedPage
  pageNo: number
  onSave: (crop: PageCrop, url: string) => void
  onRetake: () => void
  onDelete: () => void
  onBack: () => void
}) {
  const touch = useCameraAllowed()
  const rootRef = useRef<HTMLDivElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const svgRef = useRef<SVGSVGElement>(null)
  const [size, setSize] = useState({ w: 390, h: 520 })
  const [fractions, setFractions] = useState<Fractions>(() => initialFractions(page))
  const [rotation, setRotation] = useState<PageCrop["rotation"]>(page.crop?.rotation ?? 0)
  const [drag, setDrag] = useState(-1)
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(false)

  // Escape is handled on the overlay, so focus has to start inside it.
  useEffect(() => { rootRef.current?.focus() }, [])

  // Back, Delete, or the owner going away while a crop is being cut drops it: a url made after that has no owner to free it.
  const closeGen = useRef(0)
  useEffect(() => () => { closeGen.current += 1 }, [])

  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    const measure = () => {
      const r = el.getBoundingClientRect()
      if (r.width > 0 && r.height > 0) setSize({ w: r.width, h: r.height })
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const rect = containedRect(page.sourceWidth, page.sourceHeight, size.w, size.h, rotation)
  const box = imageBox(rect, rotation)
  const corners = cornersToStage(fractions, rotation, rect)

  const toStage = (e: RPointerEvent): [number, number] => {
    const r = svgRef.current!.getBoundingClientRect()
    return [((e.clientX - r.left) * size.w) / r.width, ((e.clientY - r.top) * size.h) / r.height]
  }

  async function save() {
    setSaving(true)
    setFailed(false)
    const savedAt = closeGen.current
    try {
      const crop = toPageCrop(pageNo, fractions as Corners, 1, 1, rotation)
      const cut = await warpCrop(page, crop)
      if (savedAt !== closeGen.current) return
      onSave(crop, URL.createObjectURL(cut))
    } catch {
      setFailed(true)
    } finally {
      setSaving(false)
    }
  }

  return (
    <OverlayPortal>
    <div ref={rootRef} tabIndex={-1} className="photo-stage fixed inset-0 z-scrim bg-inverse-surface text-inverse-on-surface outline-none" onKeyDown={(e) => { if (e.key === "Escape") onBack() }}>
      <div className={`absolute inset-x-0 top-0 z-sticky flex items-center gap-2.5 px-4 ${SAFE_TOP_BAR}`}>
        <button type="button" className={iconDark} aria-label="Back" onClick={onBack}><Icon.Back className="rtl:-scale-x-100" /></button>
        <h1 className="flex-1 text-lg font-bold">Page {pageNo}</h1>
        <span className="font-mono text-dense-sm font-semibold text-inverse-on-surface/70">drag the corners</span>
      </div>
      <div ref={stageRef} className="absolute inset-x-0 bottom-[170px] top-[78px]">
        <img
          src={page.originalUrl}
          alt={`Page ${pageNo}`}
          className="absolute max-w-none"
          style={{ left: box.x, top: box.y, width: box.w, height: box.h, transform: `rotate(${rotation}deg)` }}
        />
        <p id="crop-corner-hint" className="sr-only">Focus a corner, then use the arrow keys to move it.</p>
        <svg
          ref={svgRef}
          viewBox={`0 0 ${size.w} ${size.h}`}
          className="absolute inset-0 h-full w-full touch-none"
          role="group"
          aria-label="Crop corners, drag to adjust"
          onPointerMove={(e) => { if (drag >= 0) setFractions((f) => moveFraction(f, drag, toStage(e), rotation, rect)) }}
          onPointerUp={() => setDrag(-1)}
          onPointerCancel={() => setDrag(-1)}
        >
          <polygon points={corners.map((p) => p.join(",")).join(" ")} className="fill-inverse-primary/[.12] stroke-inverse-primary" strokeWidth={3} strokeLinejoin="round" />
          {corners.map(([x, y], i) => (
            <g
              key={CORNER_LABELS[i]}
              tabIndex={0}
              role="button"
              aria-roledescription="crop corner"
              aria-label={`${CORNER_LABELS[i]}, at ${Math.round(x)}, ${Math.round(y)}`}
              aria-describedby="crop-corner-hint"
              className="group cursor-grab"
              onPointerDown={(e) => {
                if (e.button !== 0) return
                setDrag(i)
                ;(e.target as Element).setPointerCapture(e.pointerId)
              }}
              onKeyDown={(e) => {
                const next = nudgeFraction(fractions, i, e.key, rotation, rect)
                if (next) { setFractions(next); e.preventDefault() }
              }}
            >
              {/* A 44px grab area around the 28px handle. */}
              <circle cx={x} cy={y} r={22} className="fill-transparent" />
              <circle cx={x} cy={y} r={14} className="fill-inverse-primary stroke-white" strokeWidth={3} />
              {/* Focus cue: a white ring outside the handle, clear of the photo behind it. */}
              <circle cx={x} cy={y} r={19} className="fill-none stroke-white opacity-0 group-focus-visible:opacity-100" strokeWidth={3} />
            </g>
          ))}
        </svg>
      </div>
      <div className={`absolute inset-x-0 bottom-0 grid gap-2 bg-inverse-surface px-4 pt-3.5 ${SAFE_BOTTOM_BAR}`}>
        {failed ? <InlineAlert>Could not save this crop. Try again.</InlineAlert> : null}
        <div className="grid grid-cols-[repeat(3,1fr)_auto] items-center gap-1.5">
          <button type="button" className={TOOL} onClick={() => setRotation(nextRotation)}><Icon.Rotate />Rotate</button>
          {touch ? <button type="button" className={TOOL} onClick={onRetake}><Icon.Camera />Retake</button> : null}
          <button type="button" className={TOOL} onClick={onDelete}><Icon.Trash />Delete</button>
          <button type="button" disabled={saving} onClick={() => void save()} className="flex h-[52px] min-w-[52px] items-center justify-center rounded-2xl bg-inverse-primary px-5 text-md font-bold text-(--md-stage-on-tide) transition-transform duration-150 ease-out disabled:opacity-50 motion-safe:active:scale-[.97]">Save</button>
        </div>
      </div>
    </div>
    </OverlayPortal>
  )
}

/** Re-warp the original photo to the saved corners, then rotate. Same homography as capture. */
async function warpCrop(page: CapturedPage, crop: PageCrop): Promise<Blob> {
  const scanner = await import("@/lib/scanner")
  const img = new Image()
  img.src = page.originalUrl
  await img.decode()
  const canvas = document.createElement("canvas")
  canvas.width = img.naturalWidth
  canvas.height = img.naturalHeight
  const ctx = canvas.getContext("2d")!
  ctx.drawImage(img, 0, 0)
  const quad = crop.corners.map(([x, y]) => ({ x: x * canvas.width, y: y * canvas.height })) as Quad
  ctx.putImageData(scanner.correctPerspective(ctx, canvas.width, canvas.height, quad), 0, 0)
  const out = document.createElement("canvas")
  const turned = crop.rotation === 90 || crop.rotation === 270
  out.width = turned ? canvas.height : canvas.width
  out.height = turned ? canvas.width : canvas.height
  const octx = out.getContext("2d")!
  octx.translate(out.width / 2, out.height / 2)
  octx.rotate((crop.rotation * Math.PI) / 180)
  octx.drawImage(canvas, -canvas.width / 2, -canvas.height / 2)
  const blob = await encodeWithinBudget((q) => new Promise((resolve) => out.toBlob(resolve, "image/jpeg", q)))
  if (!blob) throw new Error("toBlob")
  return blob
}
