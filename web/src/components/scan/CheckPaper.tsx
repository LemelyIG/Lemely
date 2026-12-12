/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { ReactNode } from "react"
import { UsageBlockedNotice } from "@/components/billing/usage-blocked-notice"
import type { BillingPaths } from "@/lib/billingPaths"
import { parseUsageBlock } from "@/lib/usageBlock"
import { confirmControl, missingPageCount, pagesCountLabel } from "@/lib/marking/viewModel"
import type { DetectResult } from "@/lib/markingTypes"
import { AppBar } from "./AppBar"
import { InlineAlert } from "./InlineAlert"
import { PageTiles } from "./MarkingBoard"
import { PAGE_COLUMN, PAGE_HEIGHT, btnPrimary, btnQuiet, btnTonal } from "./styles"

/** Three choices and a page grid outgrow the screen, and the shell's own bottom clearance never
 * reaches a full-page screen (see PHONE_PAGE_HEIGHT), so the last button would sit under the tab bar.
 * `<main>` already pads 36px. */
const CLEAR_TAB_BAR = "max-sidebar:pb-[calc(var(--bottom-nav-height)+env(safe-area-inset-bottom)-36px)]"

const SHORT_SESSION: Record<string, string> = { "May/June": "May/Jun" }

/** The mock writes the May/June session as "May/Jun"; the others already fit. */
export function shortSession(month: string): string {
  return SHORT_SESSION[month] ?? month
}

/** "Check your paper" (and, when Lemely has no scheme, "No mark scheme found"). */
export function CheckPaper({ detect, detecting, detectFailed, detectError, billingPaths = null, managedByName = null, onRetryDetect, pageCount, thumbs, emailVerified, starting, schemePending, estimate, blocked = false, canAddPages = true, onConfirm, onChange, onUploadScheme, onBack, onDownload }: {
  detect: DetectResult | null
  detecting: boolean
  detectFailed: boolean
  detectError?: unknown
  billingPaths?: BillingPaths | null
  managedByName?: string | null
  pageCount: number | null
  thumbs: string[]
  emailVerified: boolean
  starting: boolean
  /** A mark scheme is uploading; marking waits for it. */
  schemePending: boolean
  /** The cost estimate (or the usage block) shown above the buttons. */
  estimate?: ReactNode
  /** The usage gate refuses this run: marking cannot start until it clears. */
  blocked?: boolean
  /** Photos can take more pages; a single PDF cannot, so its way back is a different file. */
  canAddPages?: boolean
  /** Run detection again after the request failed. */
  onRetryDetect: () => void
  onConfirm: () => void
  onChange: () => void
  onUploadScheme: () => void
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
  const expected = paper?.expectedPages ?? null
  const sub = pageCount ? pagesCountLabel(pageCount, expected) : undefined
  const missing = pageCount ? missingPageCount(pageCount, expected) : 0
  const confirm = confirmControl({ canConfirm, detecting, starting, emailVerified, schemePending, blocked: blocked || Boolean(detectBlock), missingPages: missing })
  // With pages missing, going on is a choice beside adding them, not the only thing the screen allows.
  const choosing = missing > 0 && canConfirm && !detecting && !requestFailed
  return (
    <div className={`flex flex-col ${PAGE_COLUMN} ${PAGE_HEIGHT} ${choosing ? CLEAR_TAB_BAR : ""}`}>
      <AppBar title="Check your paper" sub={sub} onBack={onBack} onDownload={noScheme ? undefined : onDownload} />
      <div className="flex flex-1 flex-col gap-4 px-4 pb-5 pt-1">
        {detecting ? (
          <div className="grid gap-1.5 rounded-sheet bg-primary p-5 text-on-primary" aria-busy="true">
            <span className="text-lg font-bold">Finding your paper…</span>
            <span className="h-11 w-40 rounded-xl bg-on-primary/15 motion-safe:animate-pulse" />
          </div>
        ) : paper ? (
          <div className="grid gap-1.5 rounded-sheet bg-primary p-5 text-on-primary">
            <span className="text-lg font-bold">{paper.subjectName ?? paper.subjectCode}</span>
            <span dir="ltr" className="text-display-lg">{paper.code}</span>
            <span className="font-mono text-dense font-semibold text-inverse-primary">
              Paper {paper.paperNumber} · {shortSession(paper.sessionMonth)} {paper.sessionYear ?? ""} · Variant {paper.variant}
            </span>
          </div>
        ) : null}

        {refusal ? (
          // Outside the subject's window: said here, where the paper is picked, instead of "no mark scheme".
          <>
            <InlineAlert tone="info">{refusal}</InlineAlert>
            <div className="relative mt-auto grid gap-2 bg-surface">
              <button type="button" className={btnPrimary} onClick={onChange}>No, change paper</button>
            </div>
          </>
        ) : noScheme ? (
          <>
            <InlineAlert sub="Add it and we’ll mark against it.">We don’t have the mark scheme for this paper yet.</InlineAlert>
            <div className="relative mt-auto grid gap-2 bg-surface tablet:bg-transparent">
              <button type="button" className={btnPrimary} onClick={onUploadScheme} disabled={schemePending} aria-busy={schemePending || undefined}>{schemePending ? "Adding your mark scheme…" : "Upload mark scheme"}</button>
              <button type="button" className={btnTonal} onClick={onChange}>No, change paper</button>
            </div>
          </>
        ) : (
          <>
            {thumbs.length > 0 && missing === 0 ? (
              <div className="flex h-52 shrink-0 items-center justify-center" aria-hidden>
                {thumbs.slice(0, 3).map((src, i) => (
                  <img key={`${i}-${src}`} src={src} alt="" className={`h-40 w-30 shrink-0 rounded bg-surface-container-lowest object-cover object-top shadow-panel ring-1 ring-outline-variant ${i === 0 ? "-me-3 -rotate-4 rtl:rotate-4" : i === 1 ? "z-10 -me-3" : "rotate-3 rtl:-rotate-3"}`} />
                ))}
              </div>
            ) : null}
            {missing > 0 ? (
              <>
                <InlineAlert tone="info" sub={canAddPages ? "Questions on those pages won’t be marked. Add them so every question is." : "Questions on those pages won’t be marked. Choose a complete file so every question is."}>{`${missing} ${missing === 1 ? "page is" : "pages are"} missing from this scan.`}</InlineAlert>
                <PageTiles thumbs={Array.from({ length: pageCount ?? 0 }, (_, i) => thumbs[i] ?? null)} total={expected ?? undefined} />
              </>
            ) : null}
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
              ) : <p className="text-lg font-semibold leading-snug">{paper ? "Is this the paper you sat? We mark it against this mark scheme." : "Is this the paper you sat?"}</p>
            ) : null}
            {!emailVerified ? <InlineAlert tone="info">Verify your email to start marking.</InlineAlert> : null}
            {detectBlock ? <UsageBlockedNotice block={detectBlock} audience="student" paths={billingPaths} managedByName={managedByName} onRetry={onRetryDetect} /> : estimate}
            <div className="relative mt-auto grid gap-2 bg-surface tablet:bg-transparent">
              {detectBlock ? null : requestFailed && !detecting ? (
                <>
                  <button type="button" className={btnPrimary} onClick={onRetryDetect} disabled={!emailVerified}>Try again</button>
                  <button type="button" className={btnTonal} onClick={onChange} disabled={!emailVerified}>Choose paper</button>
                </>
              ) : (
                <>
                  {choosing ? (
                    <button type="button" className={btnPrimary} onClick={onBack}>{canAddPages ? "Add missing pages" : "Choose a complete file"}</button>
                  ) : null}
                  <button type="button" className={choosing ? btnTonal : btnPrimary} onClick={canConfirm ? onConfirm : onChange} disabled={confirm.disabled} aria-busy={schemePending || undefined}>
                    {confirm.label}
                  </button>
                </>
              )}
              {paper ? <button type="button" className={choosing ? btnQuiet : btnTonal} onClick={onChange}>No, change it</button> : null}
            </div>
          </>
        )}
      </div>
    </div>
  )
}
