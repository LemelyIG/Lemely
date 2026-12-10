import { Link } from "react-router-dom"
import { Binny } from "@/components/redesign"
import { buttonVariants } from "@/components/ui/button"
import { LEDGER_COPY } from "@/lib/marking/linkCopy"

/** No papers yet: what will happen, in the order it happens. Binny's head sits above the heading, clear of the text. */
export function LedgerEmpty() {
  const { title, body, path } = LEDGER_COPY.empty
  return (
    <section aria-labelledby="ledger-empty" className="grid max-w-[820px] gap-6 rounded-board bg-surface-container-lowest p-6 shadow-[inset_0_0_0_1px_var(--color-outline-variant)] tablet:p-8">
      <div className="grid justify-items-start gap-3">
        <Binny mood="open" size={56} motion="none" headCrop aria-hidden />
        <h2 id="ledger-empty" className="font-display text-3xl leading-[1.15] font-extrabold tracking-[-0.03em] text-balance text-primary">
          {title}
        </h2>
        <p className="max-w-[52ch] text-body-lg text-on-surface-variant text-pretty">{body}</p>
        <Link to="/teacher/upload" className={buttonVariants({ variant: "primary" })}>
          {LEDGER_COPY.upload}
        </Link>
      </div>
      <ol className="grid gap-4 tablet:grid-cols-4">
        {path.map((step, i) => (
          <li key={step.title} className="grid content-start gap-1 border-t border-outline-variant pt-3">
            <span className="text-data-sm tabular-nums text-on-surface-variant">{i + 1}</span>
            <span className="text-body-lg font-semibold text-on-surface">{step.title}</span>
            <span className="text-body-md text-on-surface-variant text-pretty">{step.body}</span>
          </li>
        ))}
      </ol>
    </section>
  )
}
