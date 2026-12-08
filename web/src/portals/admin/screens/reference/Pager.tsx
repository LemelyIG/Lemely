/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretLeft, CaretRight } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { pageRange } from "./referenceModel"

export function Pager({ page, total, noun, onPage }: { page: number; total: number; noun: string; onPage: (page: number) => void }) {
  const { from, to, last } = pageRange(page, total)
  return (
    <div className="flex flex-wrap items-center gap-3 px-4 py-3 text-dense-sm text-on-surface-variant">
      <p role="status" className="me-auto tabular-nums">
        {from === 0 ? `0 of ${total.toLocaleString("en-GB")}` : `${from.toLocaleString("en-GB")}–${to.toLocaleString("en-GB")} of ${total.toLocaleString("en-GB")}`} {noun}
      </p>
      {last > 1 ? (
        <div className="flex items-center gap-1">
          <Button variant="ghost" size="sm" aria-label="Previous page" className="min-w-9 pointer-coarse:min-h-11 pointer-coarse:min-w-11" disabled={page <= 1} onClick={() => onPage(page - 1)}>
            <CaretLeft size={16} aria-hidden />
          </Button>
          <span className="font-mono tabular-nums">
            {page} / {last}
          </span>
          <Button variant="ghost" size="sm" aria-label="Next page" className="min-w-9 pointer-coarse:min-h-11 pointer-coarse:min-w-11" disabled={page >= last} onClick={() => onPage(page + 1)}>
            <CaretRight size={16} aria-hidden />
          </Button>
        </div>
      ) : null}
    </div>
  )
}
