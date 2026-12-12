/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, type ReactNode } from "react"
import { UsageBlockedNotice } from "@/components/billing/usage-blocked-notice"
import type { BillingPaths } from "@/lib/billingPaths"
import { parseUsageBlock } from "@/lib/usageBlock"
import { confirmControl, missingPageCount, pagesCountLabel } from "@/lib/marking/viewModel"
import type { DetectResult } from "@/lib/markingTypes"
import { AppBar } from "./AppBar"
import { CheckPages } from "./CheckPages"
import { InlineAlert } from "./InlineAlert"
import { PaperPicker, type PaperPickerProps } from "./PaperPicker"
import { PAGE_COLUMN_WIDE, PAGE_HEIGHT, btnPrimary, btnTonal } from "./styles"

const SHORT_SESSION: Record<string, string> = { "May/June": "May/Jun" }

/** The mock writes the May/June session as "May/Jun"; the others already fit. */
export function shortSession(month: string): string {
  return SHORT_SESSION[month] ?? month
}

/** "Check your paper" (and, when Lemely has no scheme, "No mark scheme found"). */
export function CheckPaper({ detect, detecting, detectFailed, detectError, billingPaths = null, managedByName = null, onRetryDetect, pageCount, thumbs, fresh = [], paperFlash = 0, picker = null, emailVerified, starting, schemePending, estimate, blocked = false, onConfirm, onChange, onUploadScheme, onReviewOrder, onBack, onDownload }: {
  detect: DetectResult | null
  detecting: boolean
  detectFailed: boolean
  detectError?: unknown
  billingPaths?: BillingPaths | null
  managedByName?: string | null
  pageCount: number | null
  thumbs: string[]
  /** 1-based places of the pages added since the paper was first checked: they stay marked until the student confirms. */
  fresh?: number[]
  /** Bumps when the paper was just changed in place, so its card settles in once. */
  paperFlash?: number
  /** Set while the student changes the paper: the paper card is the picker, and the pages stay. */
  picker?: PaperPickerProps | null
  emailVerified: boolean
  starting: boolean
  /** A mark scheme is uploading; marking waits for it. */
  schemePending: boolean
  /** The cost estimate (or the usage block) shown above the buttons. */
  estimate?: ReactNode
  /** The usage gate refuses this run: marking cannot start until it clears. */
  blocked?: boolean
  /** Run detection again after the request failed. */
  onRetryDetect: () => void
  onConfirm: () => void
  onChange: () => void
  onUploadScheme: () => void
  /** Back to the order step with every page kept; absent when the scan is a file and has no pages to order. */
  onReviewOrder?: () => void
  onBack: () => void
  onDownload: () => void
}) {
  const paper = detect?.paper ?? null
  // A held earlier result must not show its refusal while a fresh read is under way.
  const refusal = detecting ? null : (detect?.refusal ?? null)
  const noScheme = detect?.schemeSource === "none"
  const canConfirm = Boolean(paper) || detect?.schemeSource === "own"
  const detectBlock = detecting ? null : parseUsageBlock(detectError)
  const requestFailed = !paper && detectFailed && !detectBlock
  const confirm = confirmControl({ canConfirm, detecting, starting, emailVerified, schemePending, blocked: blocked || Boolean(detectBlock) })
  const expected = paper?.expectedPages ?? null
  const sub = pageCount ? pagesCountLabel(pageCount, expected) : undefined
  const missing = pageCount ? missingPageCount(pageCount, expected) : 0
  const pageThumbs: (string | null)[] = Array.from({ length: pageCount ?? 0 }, (_, i) => thumbs[i] ?? null)
  const changing = picker !== null

  // Focus follows the picker: into it when it opens, back to the button that opened it when it closes.
  const wasChanging = useRef(false)
  useEffect(() => {
    if (changing) document.getElementById("paper-picker")?.focus({ preventScroll: true })
    else if (wasChanging.current) document.getElementById("change-paper")?.focus({ preventScroll: true })
    wasChanging.current = changing
  }, [changing])

  const pages = pageThumbs.length > 0 ? (
    <CheckPages className="tablet:col-start-2 tablet:row-start-1 tablet:row-span-3" thumbs={pageThumbs} expected={expected} fresh={fresh} kept={changing} onReviewOrder={onReviewOrder} />
  ) : null

  const identity = detecting ? (
    <div className="grid gap-1.5 rounded-sheet bg-primary p-5 text-on-primary" aria-busy="true">
      <span className="text-lg font-bold">Finding your paper…</span>
      <span className="h-11 w-40 rounded-xl bg-on-primary/15 motion-safe:animate-pulse" />
    </div>
  ) : paper ? (
    <div key={paperFlash} className="grid gap-1.5 rounded-sheet bg-primary p-5 text-on-primary motion-safe:animate-[lm-in_var(--dur-slow)_var(--ease-out)_both]">
      <span className="text-lg font-bold">{paper.subjectName ?? paper.subjectCode}</span>
      <span dir="ltr" className="text-display-lg">{paper.code}</span>
      <span className="font-mono text-dense font-semibold text-inverse-primary">
        Paper {paper.paperNumber} · {shortSession(paper.sessionMonth)} {paper.sessionYear ?? ""} · Variant {paper.variant}
      </span>
    </div>
  ) : null

  const changeButton = (label: string) => <button id="change-paper" type="button" className={btnTonal} onClick={onChange}>{label}</button>

  // The paper card comes first and the pages next, so on a phone the pages sit under the paper; a desktop
  // puts the pages in the right-hand column, beside everything else.
  const rest = picker ? (
    <PaperPicker {...picker} kept={{ count: pageCount ?? 0, thumbs: pageThumbs.filter((u): u is string => u !== null) }} />
  ) : refusal ? (
    // Outside the subject's window: said here, where the paper is picked, instead of "no mark scheme".
    <>
      <InlineAlert tone="info">{refusal}</InlineAlert>
      <div className="relative mt-auto grid gap-2 bg-surface tablet:bg-transparent">
        <button id="change-paper" type="button" className={btnPrimary} onClick={onChange}>No, change paper</button>
      </div>
    </>
  ) : noScheme ? (
    <>
      <InlineAlert sub="Add it and we’ll mark against it.">We don’t have the mark scheme for this paper yet.</InlineAlert>
      <div className="relative mt-auto grid gap-2 bg-surface tablet:bg-transparent">
        <button type="button" className={btnPrimary} onClick={onUploadScheme} disabled={schemePending} aria-busy={schemePending || undefined}>{schemePending ? "Adding your mark scheme…" : "Upload mark scheme"}</button>
        {changeButton("No, change paper")}
      </div>
    </>
  ) : (
    <>
      {missing > 0 ? <InlineAlert tone="info" sub="Go back and add them so every question gets marked.">{`${missing} ${missing === 1 ? "page is" : "pages are"} missing from this scan.`}</InlineAlert> : null}
      {!detecting && !detectBlock ? (
        requestFailed ? (
          <div className="grid gap-2 rounded-inner bg-primary-container p-4 text-primary">
            <p className="text-lg font-bold">We couldn’t check your paper just now.</p>
            <p className="text-md">Check your connection and try again, or choose the paper yourself.</p>
          </div>
        ) : !paper && detect?.schemeSource === "unknown" ? (
          <div className="grid gap-2 rounded-inner bg-primary-container p-4 text-primary">
            <p className="text-lg font-bold">Let’s find your paper.</p>
            <p className="text-md">We couldn’t identify it from these pages. You can choose it yourself.</p>
          </div>
        ) : <p className="text-lg font-semibold leading-snug tablet:text-xl">{paper ? "Is this the paper you sat? We mark it against this mark scheme." : "Is this the paper you sat?"}</p>
      ) : null}
      {!emailVerified ? <InlineAlert tone="info">Verify your email to start marking.</InlineAlert> : null}
      {detectBlock ? <UsageBlockedNotice block={detectBlock} audience="student" paths={billingPaths} managedByName={managedByName} onRetry={onRetryDetect} /> : estimate}
      <div className="relative mt-auto grid gap-2 bg-surface tablet:bg-transparent">
        {detectBlock ? null : requestFailed && !detecting ? (
          <>
            <button type="button" className={btnPrimary} onClick={onRetryDetect} disabled={!emailVerified}>Try again</button>
            <button id="change-paper" type="button" className={btnTonal} onClick={onChange} disabled={!emailVerified}>Choose paper</button>
          </>
        ) : (
          <button type="button" className={btnPrimary} onClick={canConfirm ? onConfirm : onChange} disabled={confirm.disabled} aria-busy={schemePending || undefined}>
            {confirm.label}
          </button>
        )}
        {paper ? changeButton("No, change it") : null}
      </div>
    </>
  )

  return (
    <div className={`mx-auto flex w-full max-w-140 flex-col ${PAGE_COLUMN_WIDE} ${PAGE_HEIGHT}`}>
      <AppBar title="Check your paper" sub={sub} onBack={onBack} onDownload={noScheme ? undefined : onDownload} />
      <div className="flex flex-1 flex-col gap-4 px-4 pb-5 pt-1 tablet:grid tablet:grid-cols-[392px_minmax(0,1fr)] tablet:content-start tablet:items-start tablet:gap-x-10">
        {picker ? null : identity}
        {pages}
        <div className="flex flex-1 flex-col gap-4 tablet:col-start-1 tablet:flex-none">{rest}</div>
      </div>
    </div>
  )
}
