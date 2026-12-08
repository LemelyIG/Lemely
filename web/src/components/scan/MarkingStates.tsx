/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { ReactNode } from "react"
import { Binny } from "@/components/redesign"
import { binnyFor, footerFor, pagesLabel, stoppedCopy, titleFor, type BoardTile, type MarkingView } from "@/lib/marking/viewModel"
import { savedAgo } from "@/lib/scan/queueCopy"
import { AppBar } from "./AppBar"
import { InlineAlert } from "./InlineAlert"
import { GhostTiles, PageTiles, TileBoard } from "./MarkingBoard"
import { Icon } from "./scanIcons"
import { PAGE_HEIGHT, btnOutline, btnPrimary, btnTonal, display30 } from "./styles"

export interface MarkingStatesProps {
  view: MarkingView
  role: "student" | "teacher"
  sub: string
  /** The student's own page thumbnails, one entry per page (null until drawn); ghost tiles when empty. */
  pages?: (string | null)[]
  /** Screen-reader text from the live POST stream's stages (pipelineStages). */
  liveText: string
  /** Replaces the bar title (the desktop title is longer). */
  title?: string
  /** Left out while an upload is in flight: there is nowhere safe to go back to. */
  onBack?: () => void
  onDownload?: () => void
  onRetry: () => void
  retryPending?: boolean
  onCheckPages?: () => void
  onAddPage?: () => void
  onTryNow?: () => void
  onUploadScheme?: () => void
  /** A mark scheme is uploading; marking restarts when it lands. */
  schemePending?: boolean
  onChangePaper?: () => void
  onRetryStatus?: () => void
  /** Leave a stopped or lost run for a fresh scan. */
  onScanNew?: () => void
  /** Sits above the board in every state, such as a teacher's "Marked as" line for this paper. */
  lead?: ReactNode
  /** The board of a finished paper, which a student never sees (they go to the result). */
  completeTiles?: BoardTile[]
}

/** Text left, Binny right in its own column, so it never sits over the words. */
function Hero({ view, role, children }: { view: MarkingView; role: "student" | "teacher"; children: ReactNode }) {
  const binny = binnyFor(view, role)
  return (
    <div className="flex items-center gap-3.5">
      <div className="min-w-0 flex-1">{children}</div>
      {binny ? <Binny mood={binny.mood} motion={binny.motion} size={72} aria-hidden /> : null}
    </div>
  )
}

function Status({ title, body, error = false }: { title: string; body: string; error?: boolean }) {
  return (
    <div>
      <div className={`${display30} ${error ? "text-on-error-container" : "text-primary"}`}>{title}</div>
      <div className="mt-1.5 text-pretty text-md text-on-surface-variant">{body}</div>
    </div>
  )
}

function Big({ value, unit }: { value: string | number; unit: string }) {
  return (
    <div className="text-display-xl text-primary">
      {value}<small className="text-display-md text-on-surface-variant">{unit}</small>
    </div>
  )
}

const STRIPES = "h-2 overflow-hidden rounded-bar bg-primary-container"

export function MarkingStates(props: MarkingStatesProps) {
  const { view, role } = props
  const placeholders = props.pages && props.pages.length > 0 ? <PageTiles thumbs={props.pages} /> : <GhostTiles />
  const footer = footerFor(view)

  let body: ReactNode
  switch (view.kind) {
    case "loading":
      body = <GhostTiles />
      break
    case "sending":
      body = (
        <>
          <Hero view={view} role={role}>
            <Big value={view.big} unit={view.unit} />
            <div className="mt-1 text-sm text-on-surface-variant">{view.detail}</div>
          </Hero>
          <div className="h-2 overflow-hidden rounded-bar bg-surface-container-high" role="progressbar" aria-label="Sending" aria-valuenow={view.fraction === null ? undefined : Math.round(view.fraction * 100)} aria-valuemin={0} aria-valuemax={100}>
            <b className="block h-full rounded-bar bg-primary transition-[width] duration-500 ease-out" style={{ width: view.fraction === null ? "100%" : `${view.fraction * 100}%` }} />
          </div>
          {placeholders}
        </>
      )
      break
    case "saved_offline":
      body = (
        <>
          <span className="block text-primary"><Icon.WifiOff /></span>
          <Status title="Saved. Waiting for a connection." body="Your paper is on this phone. It sends by itself when you’re back online." />
          <div className="grid min-w-0 grid-cols-[44px_1fr_auto] items-center gap-3 rounded-tile bg-surface-container-lowest p-3.5 ring-1 ring-inset ring-outline-variant">
            <span className="grid size-11 place-items-center rounded-button bg-primary-container text-primary"><Icon.Pdf /></span>
            <div className="min-w-0">
              <b className="block truncate text-md font-bold">{view.title}</b>
              <span className="font-mono text-xs font-semibold text-on-surface-variant">
                {view.pages ? `${pagesLabel(view.pages)} · ` : ""}{savedAgo(view.savedAt, Date.now())}
              </span>
            </div>
            <span className="rounded-chip bg-primary-container px-2.5 py-0.5 text-dense-sm font-semibold text-primary">Waiting</span>
          </div>
          <button type="button" className={`${btnTonal} mt-auto`} onClick={props.onTryNow}>Try now</button>
        </>
      )
      break
    case "next_in_line":
      body = (
        <>
          <Hero view={view} role={role}><Status title="Next in line" body="Marking starts when the paper ahead finishes." /></Hero>
          {placeholders}
        </>
      )
      break
    case "reading":
    case "came_back":
      body = (
        <>
          <Hero view={view} role={role}>
            {view.kind === "came_back"
              ? <Status title="Still marking" body="This paper was already being marked when you opened this page." />
              : <Status title="Reading your answers" body="Marking starts in a moment." />}
          </Hero>
          <div className={STRIPES}>
            <b className="block h-full w-full [background:repeating-linear-gradient(90deg,var(--color-primary)_0_18px,var(--color-inverse-primary)_18px_36px)]" />
          </div>
          {props.pages && props.pages.length > 0 ? placeholders : null}
        </>
      )
      break
    case "marking":
      body = (
        <>
          <Hero view={view} role={role}>
            <Big value={view.done} unit={` of ${view.total}`} />
            <div className="mt-1 text-sm text-on-surface-variant">questions marked{view.eta ? ` · ${view.eta}` : ""}</div>
          </Hero>
          <TileBoard tiles={view.tiles} />
          {view.alert ? (
            <InlineAlert action={props.onAddPage ? { label: "Add page", onClick: props.onAddPage } : undefined}>{view.alert}</InlineAlert>
          ) : null}
        </>
      )
      break
    case "stopped": {
      const copy = stoppedCopy(view.sent)
      body = (
        <>
          <Status title="Marking stopped" body="Something went wrong on our side before marking finished." error />
          {view.message ? <p className="text-sm text-on-surface-variant">{view.message}</p> : null}
          {view.tiles.length > 0 ? <TileBoard tiles={view.tiles} /> : null}
          <div className="mt-auto grid gap-2">
            <button type="button" className={btnPrimary} onClick={props.onRetry} disabled={props.retryPending}>{copy.action}</button>
            <p className="text-center text-sm text-on-surface-variant">{copy.note}</p>
            {props.onCheckPages ? <button type="button" className={btnTonal} onClick={props.onCheckPages}>Check pages</button> : null}
            {props.onScanNew ? <button type="button" className={btnTonal} onClick={props.onScanNew}>Scan a new paper</button> : null}
          </div>
        </>
      )
      break
    }
    case "no_scheme":
      body = (
        <>
          <InlineAlert sub="Add it and we’ll mark against it.">We don’t have the mark scheme for this paper yet.</InlineAlert>
          <div className="mt-auto grid gap-2">
            {props.onUploadScheme ? <button type="button" className={btnPrimary} onClick={props.onUploadScheme} disabled={props.schemePending} aria-busy={props.schemePending || undefined}>{props.schemePending ? "Adding your mark scheme…" : "Upload mark scheme"}</button> : null}
            {props.onChangePaper ? <button type="button" className={btnTonal} onClick={props.onChangePaper}>No, change paper</button> : null}
          </div>
        </>
      )
      break
    case "refused":
      body = (
        <>
          <InlineAlert tone="info">{view.message ?? "This paper can’t be marked here."}</InlineAlert>
          <div className="mt-auto grid gap-2">
            {props.onScanNew ? <button type="button" className={btnPrimary} onClick={props.onScanNew}>Scan a new paper</button> : null}
            {props.onChangePaper ? <button type="button" className={btnTonal} onClick={props.onChangePaper}>No, change paper</button> : null}
          </div>
        </>
      )
      break
    case "status_error":
      body = <InlineAlert action={props.onRetryStatus ? { label: "Try again", onClick: props.onRetryStatus } : undefined}>Couldn’t check on this paper.</InlineAlert>
      break
    case "complete":
      body = props.completeTiles && props.completeTiles.length > 0 ? <TileBoard tiles={props.completeTiles} /> : null
      break
  }

  return (
    <div className={`flex flex-col bg-surface tablet:mx-auto tablet:w-140 tablet:py-9 ${PAGE_HEIGHT}`}>
      <AppBar
        title={props.title ?? titleFor(view)}
        sub={props.sub}
        onBack={props.onBack}
        onDownload={props.onDownload}
        trailing={props.onDownload ? (
          <button type="button" className={`${btnOutline} max-tablet:hidden`} onClick={props.onDownload}><Icon.Download />Download PDF</button>
        ) : undefined}
      />
      <p className="sr-only" role="status" aria-live="polite">{props.liveText}</p>
      <div className="flex flex-1 flex-col gap-5 px-4 pb-5 pt-1">
        {props.lead}
        {body}
        {footer ? <p className="mt-auto text-center text-sm text-on-surface-variant">{footer}</p> : null}
      </div>
    </div>
  )
}
