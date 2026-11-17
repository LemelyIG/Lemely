import type { ReactNode } from "react"
import { Button } from "@/components/ui/button"

/** The mock's `.err2` block: FE1 and TE. */
export function LoadError({ heading, body, onRetry, extra }: { heading: string; body: string; onRetry: () => void; extra?: ReactNode }) {
  return (
    <div role="alert" className="flex flex-1 flex-col items-center justify-center gap-3 px-2 py-6 text-center">
      <h2 className="mt-1.5 font-display text-[28px] leading-[1.15] font-extrabold tracking-[-0.02em] text-balance text-primary">{heading}</h2>
      <p className="mb-1.5 max-w-[30ch] text-[15px] leading-[1.4] font-medium text-on-surface-variant">{body}</p>
      <Button variant="primary" className="min-h-[50px] w-full max-w-[300px] rounded-[18px] text-[15.5px]" onClick={onRetry}>
        Try again
      </Button>
      {extra}
    </div>
  )
}
