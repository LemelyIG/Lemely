/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { UploadSimple } from "@phosphor-icons/react"
import { Link } from "react-router-dom"
import { Binny } from "@/components/redesign"
import { buttonVariants } from "@/components/ui/button"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"
import { TONE_BAR } from "./LedgerParts"

const BARS = [TONE_BAR.neutral, TONE_BAR.review, TONE_BAR.waiting, TONE_BAR.released]

/** No papers yet: Binny's head above the heading, one action, then the four steps a paper walks through. */
export function LedgerEmpty() {
  const { title, body, path } = LEDGER_COPY.empty
  return (
    <section aria-labelledby="ledger-empty" className="grid justify-items-center gap-8 px-1 pt-6 pb-4 text-center">
      <div className="grid justify-items-center gap-3">
        <Binny mood="open" size={92} motion="none" headCrop aria-hidden />
        <h2 id="ledger-empty" className="font-display text-ring-num leading-[1.1] font-extrabold tracking-[-0.025em] text-balance">
          {title}
        </h2>
        <p className="max-w-[52ch] text-md text-on-surface-variant text-pretty">{body}</p>
        <Link to="/teacher/upload" className={buttonVariants({ variant: "primary", className: "mt-1" })}>
          <UploadSimple size={16} weight="bold" aria-hidden />
          {LEDGER_COPY.upload}
        </Link>
      </div>
      <ol className="grid w-full max-w-[880px] gap-x-5 gap-y-1 text-start tablet:grid-cols-4">
        {path.map((step, i) => (
          <li key={step.title} className="grid grid-cols-[4px_1fr] gap-x-3 gap-y-0.5 py-2 tablet:grid-cols-1 tablet:py-0 tablet:pt-3.5">
            <span aria-hidden className={`row-span-2 w-1 rounded-bar tablet:row-span-1 tablet:mb-2 tablet:h-[3px] tablet:w-auto ${BARS[i]}`} />
            <span className="text-md font-extrabold text-on-surface">{step.title}</span>
            <span className="text-dense text-on-surface-variant text-pretty">{step.body}</span>
          </li>
        ))}
      </ol>
    </section>
  )
}
