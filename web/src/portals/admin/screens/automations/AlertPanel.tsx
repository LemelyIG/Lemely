/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretLeft, CaretRight } from "@phosphor-icons/react"
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { Link } from "react-router-dom"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { Tabs, TabsList, TabsPanel } from "@/components/ui/tabs"
import { useToast } from "@/components/ui/toast"
import { listAlerts, resolveAlert, type Alert, type AlertStatus } from "@/lib/adminAutomations"
import type { AdminEnv } from "@/lib/adminEnv"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import { ArmButton } from "../reference/ArmButton"
import { agoText, alertLink, alertPages, automationKeys, fitAlertPage, writeFailure } from "./automationModel"

export function AlertRow({ alert, why, busy, onResolve }: { alert: Alert; why: string | null; busy: boolean; onResolve: (alert: Alert) => void }) {
  const link = alertLink(alert.link)
  const seen = agoText(alert.lastSeenAt)
  return (
    <li className="flex flex-wrap items-start gap-x-4 gap-y-2 border-t border-outline-variant px-4 py-3 first:border-t-0">
      <Chip tone={alert.severity === "high" ? "err" : "neutral"}>{alert.severity === "high" ? "High" : "Normal"}</Chip>
      <div className="min-w-0 flex-1 basis-64">
        <h3 className="m-0 text-dense-md font-semibold text-on-surface">{alert.title}</h3>
        <p className="m-0 break-words text-dense-sm text-on-surface">{alert.body}</p>
        <p className="m-0 text-dense-sm text-on-surface-variant">
          {alert.times > 1 ? `Seen ${alert.times.toLocaleString("en-GB")} times, last ${seen}` : `Seen ${seen}`}
          {alert.emailedAt ? " · Emailed" : ""}
        </p>
        {alert.resolvedAt ? (
          <p className="m-0 text-dense-sm text-on-surface-variant">
            Resolved {agoText(alert.resolvedAt)}
            {alert.resolvedByName ? ` by ${alert.resolvedByName}` : ""}
            {alert.note ? `: ${alert.note}` : ""}
          </p>
        ) : null}
        {link?.internal ? (
          <Link className="text-dense-sm font-semibold text-primary underline underline-offset-2" to={link.href}>
            Open
          </Link>
        ) : link ? (
          <a className="text-dense-sm font-semibold text-primary underline underline-offset-2" href={link.href} target="_blank" rel="noopener noreferrer">
            Open
          </a>
        ) : null}
      </div>
      {alert.resolvedAt === null ? (
        <ArmButton
          variant="secondary"
          size="sm"
          label="Resolve"
          armedLabel="Click again to resolve"
          armKey={alert.id}
          disabled={why !== null || busy}
          title={why ?? undefined}
          onConfirm={() => onResolve(alert)}
        />
      ) : null}
    </li>
  )
}

function AlertList({ status, env, why }: { status: AlertStatus; env: AdminEnv; why: string | null }) {
  const [page, setPage] = useState(1)
  const client = useQueryClient()
  const { toast } = useToast()
  const result = useQuery({
    queryKey: automationKeys.alerts(status, page),
    queryFn: ({ signal }) => listAlerts(status, page, signal),
    placeholderData: keepPreviousData,
  })
  // Resolving the last alert on a page leaves it empty: step back to one that exists.
  const fitted = fitAlertPage(page, result.data)
  useEffect(() => {
    if (fitted !== page) setPage(fitted)
  }, [fitted, page])
  const resolve = useMutation({
    mutationFn: (alert: Alert) => resolveAlert(alert.id, null, env),
    onSuccess: (_, alert) => {
      toast({ title: "Alert resolved", description: alert.title })
      void client.invalidateQueries({ queryKey: ["env", "staging", "admin", "alerts"] })
      void client.invalidateQueries({ queryKey: automationKeys.overview })
    },
    onError: (err) => toast({ variant: "error", ...writeFailure(err) }),
  })
  return (
    <QueryState
      query={result}
      skeleton={<ListSkeleton rows={3} />}
      error={{ heading: "We couldn't load alerts", body: adminLoadFailureMessage }}
      isEmpty={(data) => data.total === 0}
      empty={<p className="m-0 px-4 py-4 text-body-sm text-on-surface-variant">{status === "open" ? "No open alerts. Anything that needs you shows here." : "No resolved alerts yet."}</p>}
    >
      {(data) => {
        const last = alertPages(data)
        return (
          <>
            <ul className="m-0 list-none p-0">
              {data.rows.map((alert) => (
                <AlertRow key={alert.id} alert={alert} why={why} busy={resolve.isPending} onResolve={(row) => resolve.mutate(row)} />
              ))}
            </ul>
            {last > 1 ? (
              <div className="flex items-center justify-end gap-1 border-t border-outline-variant px-4 py-2 text-dense-sm text-on-surface-variant">
                <Button variant="ghost" size="sm" aria-label="Previous page" className="min-w-9 pointer-coarse:min-h-11 pointer-coarse:min-w-11" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                  <CaretLeft size={16} aria-hidden />
                </Button>
                <span role="status" className="font-mono tabular-nums">
                  Page {data.page} of {last}
                </span>
                <Button variant="ghost" size="sm" aria-label="Next page" className="min-w-9 pointer-coarse:min-h-11 pointer-coarse:min-w-11" disabled={page >= last} onClick={() => setPage(page + 1)}>
                  <CaretRight size={16} aria-hidden />
                </Button>
              </div>
            ) : null}
          </>
        )
      }}
    </QueryState>
  )
}

/** The alerts inbox: open ones first, resolved ones a tab away. Resolving happens in staging. */
export function AlertPanel({ env, why, open }: { env: AdminEnv; why: string | null; open: number }) {
  const [tab, setTab] = useState<AlertStatus>("open")
  return (
    <section aria-labelledby="automation-alerts" className="lm-rel-panel rounded-card">
      <Tabs value={tab} onValueChange={(value) => setTab(value as AlertStatus)}>
        <header className="flex flex-wrap items-center justify-between gap-2 px-4 pb-2 pt-4">
          <h2 id="automation-alerts" className="m-0 text-dense-lg font-bold text-on-surface">
            Alerts
          </h2>
          <TabsList
            label="Alerts"
            tabs={[
              { value: "open", label: open > 0 ? `Open (${open.toLocaleString("en-GB")})` : "Open" },
              { value: "resolved", label: "Resolved" },
            ]}
          />
        </header>
        <div className="border-t border-outline-variant">
          <TabsPanel value="open">{tab === "open" ? <AlertList status="open" env={env} why={why} /> : null}</TabsPanel>
          <TabsPanel value="resolved">{tab === "resolved" ? <AlertList status="resolved" env={env} why={why} /> : null}</TabsPanel>
        </div>
      </Tabs>
    </section>
  )
}
