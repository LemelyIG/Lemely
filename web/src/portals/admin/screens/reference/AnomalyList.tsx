/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query"
import { ArrowClockwise } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { EmptyState } from "@/components/ui/state-views"
import { Switch } from "@/components/ui/switch"
import { getSession } from "@/lib/auth/storage"
import type { AdminEnv } from "@/lib/adminEnv"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import { getReleaseSummary } from "@/lib/adminRelease"
import { listAnomalies, type AnomalyPage, type Finding } from "@/lib/adminReference"
import { driftOf, releaseKeys } from "../releases/releaseModel"
import { AnomalyRow } from "./AnomalyRow"
import { anomalyKeys, canFix } from "./anomalyModel"
import { Kept } from "./Kept"
import { Pager } from "./Pager"
import { referenceKeys } from "./referenceModel"

const PAGE_SIZE = 50

/** "4 min ago", from the time the scan finished. */
function checkedText(iso: string, now = Date.now()): string {
  const minutes = Math.floor((now - Date.parse(iso)) / 60_000)
  if (!Number.isFinite(minutes) || minutes < 1) return "just now"
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  return hours < 24 ? `${hours} h ago` : `${Math.floor(hours / 24)} d ago`
}

const findingId = (finding: Finding) => `${finding.rule} ${finding.dataset} ${finding.keyId ?? JSON.stringify(finding.key)}`

function SchemaBehind({ text }: { text: string }) {
  return (
    <li className="flex flex-col gap-3 border-t border-outline-variant px-4 py-4 first:border-t-0 shell-lg:flex-row shell-lg:items-start">
      <div className="flex-none shell-lg:w-20"><Chip tone="err">High</Chip></div>
      <div className="min-w-0 flex-1">
        <h3 className="m-0 text-dense-md font-semibold text-on-surface">Production is behind staging</h3>
        <p className="m-0 mt-1 max-w-prose text-body-sm text-on-surface-variant">{text}. Production catches up with a deployment.</p>
      </div>
    </li>
  )
}

/** Production against staging, the same comparison the automations drift row makes. */
function useSchemaGap(env: AdminEnv): { behind: string | null; note: string | null } {
  const stagingSignedIn = getSession("staging") !== null
  const staging = useQuery({ queryKey: releaseKeys.summary("staging"), queryFn: ({ signal }) => getReleaseSummary("staging", { signal }), enabled: env === "production" && stagingSignedIn, retry: false })
  const production = useQuery({ queryKey: releaseKeys.summary("production"), queryFn: ({ signal }) => getReleaseSummary("production", { signal }), enabled: env === "production", retry: false })
  if (env !== "production") return { behind: null, note: null }
  if (!stagingSignedIn) return { behind: null, note: "Can't compare with staging: sign in to staging" }
  if (staging.isPending || production.data === undefined) return { behind: null, note: null }
  const drift = driftOf(staging.data, production.data)
  if (drift.kind === "behind") return { behind: drift.text, note: null }
  return { behind: null, note: drift.kind === "unknown" ? drift.text : null }
}

export interface AnomalyListProps {
  env: AdminEnv
  writable: boolean
  page: number
  onPage: (page: number) => void
  /** Opens the finding's row in the editor; absent where nothing may be written. */
  onFix?: (finding: Finding) => void
  /** Also list findings marked expected, so a mistaken mark can be seen and undone. */
  marked: boolean
  onMarked: (marked: boolean) => void
}

/** The anomaly finder's last scan, most serious first. */
export function AnomalyList({ env, writable, page, onPage, onFix, marked, onMarked }: AnomalyListProps) {
  const client = useQueryClient()
  const query = marked ? { page, pageSize: PAGE_SIZE, includeAcked: true } : { page, pageSize: PAGE_SIZE }
  const result = useQuery({
    queryKey: anomalyKeys.list(env, query),
    queryFn: ({ signal }) => listAnomalies(query, { env, signal }),
    placeholderData: keepPreviousData,
  })
  const gap = useSchemaGap(env)
  const refresh = () => {
    void client.invalidateQueries({ queryKey: referenceKeys.summary })
    void client.invalidateQueries({ queryKey: releaseKeys.summary(env) })
    return client.invalidateQueries({ queryKey: anomalyKeys.all(env) })
  }

  return (
    <Kept
      query={result}
      skeleton={<div className="px-4 pb-4"><ListSkeleton rows={4} /></div>}
      error={{ heading: "We couldn't load the anomalies", body: adminLoadFailureMessage }}
    >
      {(data: AnomalyPage) => {
        // Open findings only: marked ones are counted on their own.
        const total = data.counts.open + Number(gap.behind !== null)
        const acked = data.counts.acked
        const shown = data.findings.length > 0 || gap.behind !== null
        return <>
          <h2 className="sr-only">Anomalies in {env}</h2>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 pb-3">
            <p role="status" className="m-0 min-w-0 flex-1 text-body-sm text-on-surface-variant">
              Checked {env} <span className="font-semibold text-on-surface">{checkedText(data.checkedAt)}</span>.{" "}
              {total === 0 ? (
                "Nothing unusual."
              ) : (
                <>
                  <span className="font-mono font-bold tabular-nums text-on-surface">{total.toLocaleString("en-GB")}</span>{" "}
                  {total === 1 ? "finding" : "findings"}, most serious first.
                </>
              )}
            </p>
            {acked > 0 || marked ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-body-sm text-on-surface-variant">
                  <span className="font-mono font-bold tabular-nums text-on-surface">{acked.toLocaleString("en-GB")}</span> marked expected
                </span>
                <Switch label="Show marked" checked={marked} onCheckedChange={onMarked} />
              </div>
            ) : null}
            <Button variant="ghost" size="sm" icon={<ArrowClockwise size={16} weight="bold" aria-hidden />} loading={result.isFetching} onClick={() => void refresh()}>
              Scan again
            </Button>
          </div>
          {data.truncated ? (
            <p role="note" className="mx-4 mb-3 rounded-inner bg-surface-container-highest px-3.5 py-2.5 text-body-sm text-on-surface">
              Some checks found more than this list holds. Fix what's here and scan again to see the rest.
            </p>
          ) : null}
          {gap.note ? (
            <p role="note" className="mx-4 mb-3 rounded-inner bg-surface-container-highest px-3.5 py-2.5 text-body-sm text-on-surface">
              {gap.note}.
            </p>
          ) : null}
          {shown ? (
            <ul aria-label="Anomalies" className="m-0 list-none p-0">
              {gap.behind !== null && page === 1 ? <SchemaBehind text={gap.behind} /> : null}
              {data.findings.map((finding) => (
                <AnomalyRow
                  key={findingId(finding)}
                  finding={finding}
                  onFix={onFix && writable && canFix(finding, env) ? () => onFix(finding) : undefined}
                  expect={writable && env === "staging" ? { env, onChanged: () => void refresh() } : undefined}
                />
              ))}
            </ul>
          ) : (
            <EmptyState kicker={null} heading={`No anomalies in ${env}`} body="The scan found nothing unusual." />
          )}
          {data.total > PAGE_SIZE ? <Pager page={page} total={data.total} noun="findings" onPage={onPage} /> : null}
        </>
      }}
    </Kept>
  )
}
