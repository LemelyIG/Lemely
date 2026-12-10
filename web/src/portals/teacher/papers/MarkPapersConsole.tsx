/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useMemo, useState } from "react"
import { Link, useNavigate } from "react-router-dom"
import { useQueryClient } from "@tanstack/react-query"
import { ReleaseConfirmSheet } from "@/components/scan/BatchSheet"
import { useCan } from "@/components/acting/acting-state"
import { Button, buttonVariants } from "@/components/ui/button"
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { CardGridSkeleton } from "@/components/ui/loading-shapes"
import { PageHeading } from "@/components/ui/page-heading"
import { QueryState } from "@/components/ui/query-state"
import { useToast } from "@/components/ui/toast"
import { useDeleteTeacherPaper, usePapers } from "@/lib/hooks/useTeacherApi"
import { useChooseStudent, useReleaseBatch, useRetryCoverRead } from "@/lib/hooks/useMarkingApi"
import { BATCH_COPY, LEDGER_COPY } from "@/lib/marking/linkCopy"
import { releaseErrorCopy, type LinkActionKind, type LinkProblem } from "@/lib/marking/viewModel"
import type { StudentOption } from "@/lib/markingTypes"
import { RETENTION_DAYS } from "@/lib/paperDeletion"
import { teacherLoadFailureMessage, teacherMutationFailureMessage } from "@/lib/teacherOutcome"
import { cn } from "@/lib/utils"
import { LedgerCard } from "./LedgerCard"
import { LedgerEmpty } from "./LedgerEmpty"
import { LedgerSheet } from "./LedgerSheet"
import {
  asLedgerPaper,
  filterLedger,
  funnelCounts,
  openPath,
  sortLedger,
  summaryLine,
  waitingBatches,
  type CardAction,
  type Funnel,
  type LedgerPaper,
  type LedgerTab,
} from "./markPapersViewModel"

/*
 * Grading (/teacher/grading): every paper in one list, in the order it moves through marking, with the ones
 * that need the teacher first. The funnel on top counts each step and filters the list. A paper's sheet holds
 * the detail; Release works on a paper's batch, as it does on the upload screen.
 */

const FUNNEL: { id: Exclude<LedgerTab, "all">; tone: string }[] = [
  { id: "processing", tone: "text-on-surface" },
  { id: "review", tone: "text-on-tertiary-container" },
  { id: "waiting", tone: "text-primary" },
  { id: "released", tone: "text-success-text" },
]

function FunnelBar({ counts, tab, onTab }: { counts: Funnel; tab: LedgerTab; onTab: (tab: LedgerTab) => void }) {
  return (
    <div role="group" aria-label="Filter papers" className="grid grid-cols-2 gap-2 tablet:grid-cols-4">
      {FUNNEL.map(({ id, tone }) => {
        const active = tab === id
        return (
          <button
            key={id}
            type="button"
            aria-pressed={active}
            onClick={() => onTab(active ? "all" : id)}
            className={cn(
              "grid min-h-11 content-center gap-0.5 rounded-row px-4 py-3 text-start transition-colors duration-[var(--dur-fast)]",
              "shadow-[inset_0_0_0_1px_var(--color-outline-variant)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              active ? "bg-primary-container shadow-[inset_0_0_0_2px_var(--color-primary)]" : "bg-surface-container-lowest hover:bg-surface-container-low",
            )}
          >
            <span className={cn("text-display-sm tabular-nums", counts[id] === 0 ? "text-on-surface-variant" : tone)}>{counts[id]}</span>
            <span className="text-data-md text-on-surface-variant">{LEDGER_COPY.funnel[id]}</span>
          </button>
        )
      })}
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
  const [releaseBatches, setReleaseBatches] = useState<{ batchId: string; count: number; missing: number }[] | null>(null)
  const [releasePending, setReleasePending] = useState(false)
  const [releaseError, setReleaseError] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<LedgerPaper | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [problems, setProblems] = useState<Record<string, { problem: LinkProblem; option: StudentOption | null }>>({})

  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["teacher", "papers"] })

  const ledger = useMemo(() => sortLedger((papersQuery.data?.papers ?? []).map(asLedgerPaper)), [papersQuery.data])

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

  /** Release works on a batch: one batch for a paper, every batch with papers waiting for the group. */
  function askRelease(all: LedgerPaper[], batchIds: string[]) {
    const targets = batchIds.map((batchId) => {
      const inBatch = all.filter((p) => p.lifecycle === "waiting" && p.batchId === batchId)
      const missing = inBatch.filter((p) => p.link?.state !== "auto" && p.link?.state !== "confirmed").length
      return { batchId, count: inBatch.length, missing }
    })
    if (targets.length === 0) return
    setReleaseError(null)
    setReleaseBatches(targets)
  }

  async function confirmRelease() {
    if (!releaseBatches) return
    setReleasePending(true)
    setReleaseError(null)
    try {
      for (const t of releaseBatches) await release.mutateAsync(t.batchId)
      setReleaseBatches(null)
      toast({ title: BATCH_COPY.releasedNote, variant: "success" })
      refresh()
    } catch (e) {
      setReleaseError(releaseErrorCopy(e))
    } finally {
      setReleasePending(false)
    }
  }

  function act(paper: LedgerPaper, action: NonNullable<CardAction>, all: LedgerPaper[]) {
    switch (action.kind) {
      case "review": return navigate(openPath(paper) ?? "/teacher/review")
      case "open": return navigate(openPath(paper) ?? "/teacher/review")
      case "release": return paper.batchId ? askRelease(all, [paper.batchId]) : undefined
      case "retry": return setSheetId(paper.id)
    }
  }

  function open(paper: LedgerPaper) {
    const path = openPath(paper)
    if (path) return navigate(path)
    setSheetId(paper.id)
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
  const waiting = waitingBatches(ledger)
  const waitingCount = waiting.reduce((n, b) => n + b.count, 0)
  const loaded = papersQuery.data !== undefined

  return (
    <div className="flex flex-col gap-5">
      <header className="flex flex-wrap items-end gap-x-4 gap-y-3">
        <div className="me-auto min-w-0">
          <PageHeading repeatsTitle={false} className="font-display text-4xl leading-[1.1] font-extrabold tracking-[-0.03em] text-primary">
            {LEDGER_COPY.title}
          </PageHeading>
          {loaded && ledger.length > 0 ? <p className="mt-1 text-body-md text-on-surface-variant tabular-nums">{summaryLine(ledger.length, counts.processing)}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <Button variant="text" size="sm" onClick={() => navigate("/teacher/review")}>
            {LEDGER_COPY.openQueue}
          </Button>
          {waitingCount > 0 ? (
            <Button variant="secondary" size="sm" onClick={() => askRelease(ledger, waiting.map((b) => b.batchId))}>
              {LEDGER_COPY.releaseN(waitingCount)}
            </Button>
          ) : null}
          <Link to="/teacher/upload" className={buttonVariants({ variant: "primary", size: "sm" })}>
            {LEDGER_COPY.upload}
          </Link>
        </div>
      </header>
      <QueryState
        query={papersQuery}
        skeleton={<CardGridSkeleton count={4} />}
        error={{ heading: "Couldn't load papers", body: teacherLoadFailureMessage }}
      >
        {() => {
          const shown = filterLedger(ledger, tab)
          const sheetPaper = ledger.find((p) => p.id === sheetId) ?? null
          const confirmSheetReady = releaseBatches?.reduce((n, b) => n + b.count, 0) ?? 0
          const confirmSheetMissing = releaseBatches?.reduce((n, b) => n + b.missing, 0) ?? 0

          return (
            <>

              {ledger.length === 0 ? (
                <LedgerEmpty />
              ) : (
                <>
                  {ledger.length > 2 ? <FunnelBar counts={counts} tab={tab} onTab={setTab} /> : null}
                  {shown.length === 0 ? (
                    <p className="rounded-board bg-surface-container-low p-6 text-body-md text-on-surface-variant">{LEDGER_COPY.nothingInTab}</p>
                  ) : (
                    <ul className="grid gap-3" aria-label="Papers">
                      {shown.map((paper) => (
                        <li key={paper.id}>
                          <LedgerCard
                            paper={paper}
                            chooser={chooserFor(paper)}
                            onLinkAction={(kind) => linkAction(paper, kind)}
                            onOpen={() => open(paper)}
                            onAction={(a) => act(paper, a, ledger)}
                            actionPending={releasePending}
                          />
                        </li>
                      ))}
                    </ul>
                  )}
                  {ledger.length <= 2 ? (
                    <p className="max-w-[52ch] text-body-md text-on-surface-variant text-pretty">
                      {LEDGER_COPY.sparse}{" "}
                      <Link to="/teacher/upload" className="font-semibold text-primary underline underline-offset-2">
                        {LEDGER_COPY.upload}
                      </Link>
                    </p>
                  ) : null}
                </>
              )}

              <LedgerSheet
                paper={sheetPaper}
                chooser={sheetPaper ? chooserFor(sheetPaper) : null}
                onLinkAction={(kind) => sheetPaper && linkAction(sheetPaper, kind)}
                onClose={() => setSheetId(null)}
                onAction={(a) => sheetPaper && act(sheetPaper, a, ledger)}
                onDelete={sheetPaper?.canDelete && canDeleteRole ? () => { setDeleteError(null); setDeleteTarget(sheetPaper) } : null}
                releasePending={releasePending}
              />
              <ReleaseConfirmSheet
                open={releaseBatches !== null}
                onOpenChange={(o) => !o && setReleaseBatches(null)}
                ready={confirmSheetReady}
                missing={confirmSheetMissing}
                onConfirm={() => void confirmRelease()}
                pending={releasePending}
                error={releaseError}
              />
            </>
          )
        }}
      </QueryState>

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
