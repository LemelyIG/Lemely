/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { CSSProperties } from "react"
import type { BoardTile } from "@/lib/marking/viewModel"

const TILE: Record<BoardTile["state"], string> = {
  waiting: "bg-surface-container text-on-surface-variant",
  done: "bg-primary-container text-primary",
  now: "bg-surface-container-lowest text-primary ring-2 ring-inset ring-primary",
  blank: "bg-transparent text-on-surface-variant outline-2 -outline-offset-2 outline-dashed outline-on-surface-variant/50",
  missing: "bg-error-container text-on-error-container",
  stopped: "bg-error-container text-on-error-container",
}

const SR: Record<BoardTile["state"], string> = {
  waiting: "waiting", done: "marked", now: "marking now", blank: "blank", missing: "page missing", stopped: "stopped",
}

const TILE_SIZE = "min-h-18"

/** The question board: 4 columns, 7 from tablet (or always 7 when `wide`). Exported so L12 can reuse it. */
export function TileBoard({ tiles, wide = false, waiting = false }: { tiles: BoardTile[]; wide?: boolean; waiting?: boolean }) {
  return (
    <ul className={`grid gap-2.5 ${wide ? "grid-cols-7" : "grid-cols-4 tablet:grid-cols-7"}`} aria-label="Questions">
      {tiles.map((t) => (
        <li
          key={t.key}
          aria-label={`${t.label}, ${SR[t.state]}`}
          className={`grid ${TILE_SIZE} place-content-center justify-items-center gap-0.5 rounded-inner px-1 py-2 text-center text-data-lg transition-[background-color,box-shadow] duration-200 ease-out ${TILE[t.state]} ${waiting ? "opacity-55" : ""}`}
        >
          {t.label}
          {t.note ? <small className="font-sans text-2xs font-semibold leading-tight tracking-wide">{t.note}</small> : null}
        </li>
      ))}
    </ul>
  )
}

/** Unlabelled ghost tiles for states before the question count is known. */
export function GhostTiles({ count = 12 }: { count?: number }) {
  return (
    <div className="grid grid-cols-4 gap-2.5 tablet:grid-cols-7" aria-hidden>
      {Array.from({ length: count }, (_, i) => <span key={i} className={`${TILE_SIZE} rounded-inner bg-surface-container opacity-55`} />)}
    </div>
  )
}

/**
 * Columns for `count` page tiles, between `min` and `max`. Up to `base` pages the grid keeps `base`
 * columns, so a lone page is never drawn full width. Beyond that the rows are evenly filled (8 pages:
 * 4 + 4, not 7 + 1); when that would leave a single tile on the last row, one row more or fewer is
 * tried instead (13 pages: 5 + 5 + 3, not 4 x 3 + 1).
 */
function tileColumns(count: number, base: number, min: number, max: number): number {
  if (count <= base) return base
  const rows = Math.ceil(count / base)
  for (const tryRows of [rows, rows + 1, rows - 1, rows + 2]) {
    const cols = Math.ceil(count / Math.max(1, tryRows))
    if (cols >= min && cols <= max && count % cols !== 1) return cols
  }
  return base
}

/**
 * The student's own pages before marking starts: one numbered tile per page, filled with that page's
 * thumbnail as soon as the browser has drawn it (`null` until then).
 */
export function PageTiles({ thumbs, total }: { thumbs: (string | null)[]; total?: number }) {
  const missing = Math.max(0, (total ?? 0) - thumbs.length)
  const all = thumbs.length + missing
  return (
    <div className="grid grid-cols-[repeat(var(--tile-cols-phone),minmax(0,1fr))] gap-2.5 tablet:grid-cols-[repeat(var(--tile-cols),minmax(0,1fr))]" style={{ "--tile-cols-phone": tileColumns(all, 4, 3, 5), "--tile-cols": tileColumns(all, 7, 4, 7) } as CSSProperties} aria-hidden>
      {thumbs.map((src, i) => (
        <span key={i} className="relative aspect-3/4 overflow-hidden rounded-inner bg-surface-container ring-1 ring-inset ring-outline-variant/60">
          {src ? <img src={src} alt="" className="size-full object-cover object-top" /> : null}
          <b className={`absolute bottom-1 start-1 grid min-w-5 place-items-center rounded-chip px-1 font-mono text-2xs font-semibold leading-5 ${src ? "bg-surface/85 text-on-surface" : "text-on-surface-variant"}`}>{i + 1}</b>
        </span>
      ))}
      {Array.from({ length: missing }, (_, i) => (
        <span key={`missing-${i}`} className="relative aspect-3/4 rounded-inner border-2 border-dashed border-error/50 bg-error-container/30">
          <b className="absolute bottom-1 start-1 grid min-w-5 place-items-center px-1 font-mono text-2xs font-semibold leading-5 text-on-error-container">{thumbs.length + i + 1}</b>
        </span>
      ))}
    </div>
  )
}
