/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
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
