/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useMemo, useState, type ReactNode } from "react"
import { Link, useNavigate } from "react-router-dom"
import { useQueryClient } from "@tanstack/react-query"
import { ArrowCounterClockwise, ListBullets, UploadSimple, Warning } from "@phosphor-icons/react"
import { ReleaseConfirmSheet } from "@/components/scan/BatchSheet"
import { useCan } from "@/components/acting/acting-state"
import { buttonVariants } from "@/components/ui/button"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { PageHeading } from "@/components/ui/page-heading"
import { useToast } from "@/components/ui/toast"
import { useDeleteTeacherPaper, usePapers } from "@/lib/hooks/useTeacherApi"
import { useBatch, useChooseStudent, useReleaseBatch, useRetryCoverRead } from "@/lib/hooks/useMarkingApi"
import { BATCH_COPY, LEDGER_COPY, LINK_COPY } from "@/lib/marking/linkCopy"
import { releaseErrorCopy, type LinkActionKind, type LinkProblem } from "@/lib/marking/viewModel"
import type { StudentOption } from "@/lib/markingTypes"
import { isOfflineFailure } from "@/lib/offlineFailure"
import { RETENTION_DAYS } from "@/lib/paperDeletion"
import { teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import { cn } from "@/lib/utils"
import { LedgerCard } from "./LedgerCard"
import { LedgerEmpty } from "./LedgerEmpty"
import { BTN_MD, BTN_OUTLINED, TONE_BAR } from "./LedgerParts"
import { LedgerSheet } from "./LedgerSheet"
import {
  filterLedger,
  funnelCounts,
  sortLedger,
  summaryLine,
  type CardAction,
  type Funnel,
  type LedgerPaper,
  type LedgerTab,
} from "./markPapersViewModel"

/*
 * Grading (/teacher/grading): every paper in one list, in the order it moves through marking, with the ones
 * that need the teacher first. The funnel on top counts each step and filters the list, as the tabs do. A paper's
 * sheet holds the detail; Release works on a paper's batch, as it does on the upload screen.
 */

const FUNNEL: { id: Exclude<LedgerTab, "all">; bar: string }[] = [
  { id: "processing", bar: TONE_BAR.neutral },
  { id: "review", bar: TONE_BAR.review },
  { id: "waiting", bar: TONE_BAR.waiting },
  { id: "released", bar: TONE_BAR.released },
]

const GRID = "grid grid-cols-[repeat(auto-fill,minmax(min(100%,310px),1fr))] gap-3"

/** Four counts that are also the filter: a tile's coloured underline is its step's colour everywhere on the page. */
function FunnelBar({ counts, tab, onTab }: { counts: Funnel; tab: LedgerTab; onTab: (tab: LedgerTab) => void }) {
  return (
    <div role="group" aria-label="Filter papers" className="grid grid-cols-2 gap-1 tablet:grid-cols-4">
      {FUNNEL.map(({ id, bar }) => {
        const active = tab === id
        return (
          <button
            key={id}
            type="button"
            aria-pressed={active}
            onClick={() => onTab(active ? "all" : id)}
            className={cn(
              "relative flex min-h-[74px] flex-col justify-between gap-1.5 overflow-hidden rounded-row px-3.5 pt-3 pb-3.5 text-start transition-colors duration-[var(--dur-fast)]",
              "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              active
                ? "bg-surface-container shadow-[inset_0_0_0_1px_var(--color-primary)]"
                : "bg-surface-container-low shadow-[inset_0_0_0_1px_var(--color-outline-variant)] hover:bg-surface-container",
            )}
          >
            <span className="font-display text-ring-num leading-none font-extrabold tracking-[-0.02em] tabular-nums">{counts[id]}</span>
            <span className="text-dense font-semibold text-on-surface-variant">{LEDGER_COPY.funnel[id]}</span>
            <span aria-hidden className={cn("absolute inset-x-0 bottom-0 h-[3px]", bar)} />
          </button>
        )
      })}
    </div>
  )
}

function TabRow({ counts, total, tab, onTab }: { counts: Funnel; total: number; tab: LedgerTab; onTab: (tab: LedgerTab) => void }) {
  const tabs: { id: LedgerTab; n: number }[] = [
    { id: "all", n: total },
    { id: "processing", n: counts.processing },
    { id: "review", n: counts.review },
    { id: "waiting", n: counts.waiting },
    { id: "released", n: counts.released },
  ]
  return (
    <div role="tablist" aria-label="Papers by step" className="flex overflow-x-auto border-b border-outline-variant [scrollbar-width:none]">
      {tabs.map(({ id, n }) => {
        const on = tab === id
        return (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={on}
            onClick={() => onTab(id)}
            className={cn(
              "relative inline-flex min-h-11 flex-none items-center gap-2 px-3.5 text-sm font-bold whitespace-nowrap transition-colors duration-[var(--dur-fast)] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary",
              on ? "text-on-surface" : "text-on-surface-variant hover:text-on-surface",
            )}
          >
            {LEDGER_COPY.tab[id]}
            <span className={cn("rounded-pill px-[7px] py-0.5 font-mono text-xs leading-none font-semibold tabular-nums", on ? "bg-primary-container text-on-primary-container" : "bg-surface-container text-on-surface-variant")}>{n}</span>
            {on ? <span aria-hidden className="absolute inset-x-2.5 bottom-0 h-[3px] rounded-t-[3px] bg-primary" /> : null}
          </button>
        )
      })}
    </div>
  )
}

/** The first load: the funnel, the tab row and a few cards, in their final places. */
function LedgerSkeleton() {
  const pulse = "bg-surface-container-highest animate-lm-pulse"
  return (
    <div role="status" aria-label={LEDGER_COPY.loadingLabel} className="mt-5.5">
      <div className={cn(pulse, "h-[74px] rounded-row")} />
      <p className="mt-4.5 flex min-h-11 items-center border-b border-outline-variant px-3.5 text-sm font-bold text-on-surface-variant">{LEDGER_COPY.loadingLabel}</p>
      <div className={cn(GRID, "mt-3.5")}>
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className={cn(pulse, "h-[150px] rounded-inner")} />
        ))}
      </div>
    </div>
  )
}

function LoadError({ offline, onRetry }: { offline: boolean; onRetry: () => void }) {
  return (
    <div role="alert" className="mt-5.5 flex items-start gap-2.5 rounded-inner bg-error-container px-3.5 py-3 text-on-error-container">
      <Warning size={18} weight="bold" aria-hidden className="mt-px flex-none" />
      <div className="grid justify-items-start gap-2.5">
        <p className="text-sm font-semibold">{offline ? LEDGER_COPY.offline : LEDGER_COPY.loadError}</p>
        <button
          type="button"
          onClick={onRetry}
          className="inline-flex h-9 items-center gap-1.5 rounded-md border border-current px-3 text-dense font-bold transition-colors hover:bg-on-error-container/10 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-current"
        >
          <ArrowCounterClockwise size={14} weight="bold" aria-hidden />
          Try again
        </button>
      </div>
    </div>
  )
}

export function MarkPapersConsole() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { toast } = useToast()
  const papersQuery = usePapers()
  const canDeleteRole = useCan("manage_classes")
  const deletePaper = useDeleteTeacherPaper()
  const chooseStudent = useChooseStudent()
  const retryRead = useRetryCoverRead()
  const release = useReleaseBatch()

  const [tab, setTab] = useState<LedgerTab>("all")
  const [sheetId, setSheetId] = useState<string | null>(null)
  const [releaseBatchId, setReleaseBatchId] = useState<string | null>(null)
  const releaseBatch = useBatch(releaseBatchId)
  const batch = releaseBatch.data
  const ready = batch?.released ? batch.papers.filter((p) => p.notShown).length : batch?.readyToRelease ?? 0
  const [releasePending, setReleasePending] = useState(false)
  const [releaseError, setReleaseError] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<LedgerPaper | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [problems, setProblems] = useState<Record<string, { problem: LinkProblem; option: StudentOption | null }>>({})

  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["teacher", "papers"] })

  const ledger = useMemo(() => sortLedger(papersQuery.data?.papers ?? []), [papersQuery.data])

  async function choose(paper: LedgerPaper, option: StudentOption | null) {
    const result = await chooseStudent(paper.id, option, paper.batchId)
    if (!result.ok) {
      setProblems((p) => ({ ...p, [paper.id]: { problem: result.problem, option } }))
      return
    }
    setProblems((p) => {
      const { [paper.id]: _gone, ...rest } = p
      return rest
    })
    refresh()
  }

  function linkAction(paper: LedgerPaper, kind: LinkActionKind) {
    switch (kind) {
      case "leave_unlinked": return void choose(paper, null)
      case "go_to_classes": return navigate("/teacher/classes")
      case "retry_read":
        return retryRead.mutate(paper.id, {
          onSuccess: refresh,
          onError: (e) => toast({ title: "Couldn’t check the name", description: teacherMutationFailureMessage(e), variant: "error" }),
        })
      case "retry_save": {
        const failed = problems[paper.id]
        return failed ? void choose(paper, failed.option) : undefined
      }
    }
  }

  const chooserFor = (paper: LedgerPaper) => ({ paperId: paper.id, onChoose: (option: StudentOption | null) => void choose(paper, option) })

  function askRelease(batchId: string) {
    setReleaseError(null)
    setReleaseBatchId(batchId)
  }

  async function confirmRelease() {
    if (!releaseBatchId || ready === 0 || releaseBatch.isError) return
    setReleasePending(true)
    setReleaseError(null)
    try {
      const result = await release.mutateAsync(releaseBatchId)
      refresh()
      if (result.papers.some((p) => p.notShown)) {
        setReleaseError(`${LINK_COPY.notShown}. ${LINK_COPY.tryAgain}.`)
        return
      }
      setReleaseBatchId(null)
      toast({ title: BATCH_COPY.releasedNote, variant: "success" })
    } catch (e) {
      setReleaseError(releaseErrorCopy(e))
    } finally {
      setReleasePending(false)
    }
  }

  function act(paper: LedgerPaper, action: NonNullable<CardAction>) {
    if (action.kind === "release" && paper.batchId) askRelease(paper.batchId)
    if (action.kind === "retry") setSheetId(paper.id)
  }

  async function confirmDelete() {
    if (!deleteTarget) return
    try {
      await deletePaper.mutateAsync({ paperId: deleteTarget.id })
      setDeleteTarget(null)
      setSheetId(null)
    } catch (err) {
      setDeleteError(teacherMutationFailureMessage(err))
    }
  }

  const counts = funnelCounts(ledger)
  const loaded = papersQuery.data !== undefined
  const shown = filterLedger(ledger, tab)
  const sheetPaper = ledger.find((p) => p.id === sheetId) ?? null
  const headerBtn = "flex-1 px-3 tablet:flex-none tablet:px-4"

  let body: ReactNode
  if (papersQuery.isPending) body = <LedgerSkeleton />
  else if (papersQuery.isError || !loaded) body = <LoadError offline={isOfflineFailure(papersQuery.error)} onRetry={() => void papersQuery.refetch()} />
  else if (ledger.length === 0) body = <LedgerEmpty />
  else
    body = (
      <>
        <div className="mt-5.5">
          <FunnelBar counts={counts} tab={tab} onTab={setTab} />
        </div>
        <div className="mt-4.5">
          <TabRow counts={counts} total={ledger.length} tab={tab} onTab={setTab} />
        </div>
        {shown.length === 0 ? (
          <p className="mt-3.5 rounded-inner px-4 py-10 text-center text-sm font-medium text-on-surface-variant shadow-[inset_0_0_0_1px_var(--color-outline-variant)]">{LEDGER_COPY.nothingInTab}</p>
        ) : (
          <ul className={cn(GRID, "mt-3.5")} aria-label="Papers">
            {shown.map((paper) => (
              <li key={paper.id}>
                <LedgerCard
                  paper={paper}
                  chooser={chooserFor(paper)}
                  problem={problems[paper.id]?.problem}
                  selected={paper.id === sheetId}
                  onLinkAction={(kind) => linkAction(paper, kind)}
                  onOpen={() => setSheetId(paper.id)}
                  onAction={(a) => act(paper, a)}
                  actionPending={releasePending || (releaseBatchId !== null && releaseBatch.isPending)}
                />
              </li>
            ))}
          </ul>
        )}
        {ledger.length <= 2 ? (
          <p className="mt-5.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-sm font-medium text-on-surface-variant">
            <UploadSimple size={16} weight="bold" aria-hidden className="flex-none" />
            <span className="text-pretty">{LEDGER_COPY.sparse}</span>
            <Link to="/teacher/upload" className="font-bold text-primary underline underline-offset-3">
              {LEDGER_COPY.upload}
            </Link>
          </p>
        ) : null}
      </>
    )

  return (
    <div className="flex flex-col pb-4">
      <header className="flex flex-wrap items-end gap-3">
        <div className="me-auto min-w-0">
          <PageHeading repeatsTitle className="font-display text-ring-num leading-[1.05] font-extrabold tracking-[-0.025em] tablet:text-3xl">
            {LEDGER_COPY.title}
          </PageHeading>
          {loaded && ledger.length > 0 ? <p className="mt-1 text-sm font-medium text-on-surface-variant tabular-nums">{summaryLine(ledger.length, counts.processing)}</p> : null}
        </div>
        <div className="flex w-full gap-2.5 tablet:w-auto">
          <Link to="/teacher/review" className={cn(buttonVariants({ variant: "secondary" }), BTN_MD, BTN_OUTLINED, headerBtn)}>
            <ListBullets size={16} weight="bold" aria-hidden className="hidden tablet:block" />
            {LEDGER_COPY.openQueue}
          </Link>
          <Link to="/teacher/upload" className={cn(buttonVariants({ variant: "primary" }), BTN_MD, headerBtn)}>
            <UploadSimple size={16} weight="bold" aria-hidden className="hidden tablet:block" />
            {LEDGER_COPY.upload}
          </Link>
        </div>
      </header>

      {body}

      <LedgerSheet
        paper={sheetPaper}
        chooser={sheetPaper ? chooserFor(sheetPaper) : null}
        problem={sheetPaper ? problems[sheetPaper.id]?.problem : undefined}
        onLinkAction={(kind) => sheetPaper && linkAction(sheetPaper, kind)}
        onClose={() => setSheetId(null)}
        onAction={(a) => sheetPaper && act(sheetPaper, a)}
        onDelete={sheetPaper?.canDelete && canDeleteRole ? () => { setDeleteError(null); setDeleteTarget(sheetPaper) } : null}
        releasePending={releasePending || (releaseBatchId !== null && releaseBatch.isPending)}
      />
      <ReleaseConfirmSheet
        open={releaseBatchId !== null && !releaseBatch.isPending}
        onOpenChange={(o) => !o && setReleaseBatchId(null)}
        ready={ready}
        missing={batch?.namesNeedYou ?? 0}
        blocked={releaseBatch.isError}
        onConfirm={() => void confirmRelease()}
        pending={releasePending}
        error={releaseBatch.isError ? LEDGER_COPY.batchLoadError : releaseError}
      />
      <ConfirmModal
        open={deleteTarget !== null}
        title="Delete this paper?"
        consequence={`It moves to Recently deleted, where you can restore it for ${RETENTION_DAYS} days.`}
        confirmLabel="Delete"
        pendingLabel="Deleting…"
        pending={deletePaper.isPending}
        error={deleteError}
        destructive
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  )
}
