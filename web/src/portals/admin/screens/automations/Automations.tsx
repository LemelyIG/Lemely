/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { Link } from "react-router-dom"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { useToast } from "@/components/ui/toast"
import { getAutomations, runJob, setJobEnabled, type AutomationsOverview, type Job } from "@/lib/adminAutomations"
import { activeEnv, isAdminHost, type AdminEnv } from "@/lib/adminEnv"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import { getReleaseSummary } from "@/lib/adminRelease"
import { getSession } from "@/lib/auth/storage"
import { cn } from "@/lib/utils"
import { useEnvSwitch } from "../../environment/useEnvSwitch"
import { releaseKeys } from "../releases/releaseModel"
import "../releases/releases.css"
import { AlertPanel } from "./AlertPanel"
import { JOB_GRID, JobRow } from "./JobRow"
import { automationAccess, automationKeys, controlsIn, driftOf, jobChanged, pageVisible, pollEvery, undoTarget, withJob, writeFailure } from "./automationModel"

const ADMIN_SITE = "https://admin.lemelyig.com/platform/automations"

function Header() {
  return (
    <header className="flex flex-col gap-3">
      <div className="min-w-0">
        <h1 className="text-display-lg text-on-surface">Automations</h1>
        <p className="max-w-prose text-body-md text-on-surface-variant">
          Jobs that watch the sources and check the data on a schedule. Each one starts switched off. Whatever they find waits in staging as drafts until someone publishes it.
        </p>
      </div>
      <p className="lm-rel-panel m-0 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-card px-4 py-3 text-body-sm text-on-surface">
        <span className="min-w-0 flex-1">Automations never write to production. Promote staging through Releases.</span>
        <Link className="font-semibold text-primary underline underline-offset-2" to="/platform/releases">
          Open Releases
        </Link>
      </p>
    </header>
  )
}

/** Production's datasets against staging's. A row to read, with nothing to press. */
function DriftRow({ productionSignedIn }: { productionSignedIn: boolean }) {
  const staging = useQuery({ queryKey: releaseKeys.summary("staging"), queryFn: ({ signal }) => getReleaseSummary("staging", { signal }) })
  const production = useQuery({
    queryKey: releaseKeys.summary("production"),
    queryFn: ({ signal }) => getReleaseSummary("production", { signal }),
    enabled: productionSignedIn,
  })
  const drift = driftOf(staging.data, production.data)
  const tone = drift.kind === "match" ? "ok" : drift.kind === "behind" ? "warn" : "neutral"
  return (
    <li className="border-t border-outline-variant">
      <div className={cn("grid grid-cols-[2.5rem_minmax(0,1fr)] gap-x-2 gap-y-2 px-2 py-3", JOB_GRID)}>
        <span aria-hidden />
        <div className="min-w-0">
          <h3 className="m-0 text-dense-md font-semibold text-on-surface">Environment drift</h3>
          <p className="m-0 text-dense-sm text-on-surface-variant">Compares the datasets students see with staging&rsquo;s.</p>
          <p className="m-0 text-dense-sm font-medium text-on-surface">Reports only. Never changes data.</p>
        </div>
        <p className="m-0 text-dense-sm text-on-surface">
          <span className="text-on-surface-variant @3xl/jobs:sr-only">Schedule: </span>
          On every visit
        </p>
        <div className="flex flex-col gap-1 @3xl/jobs:col-span-3">
          <span>
            <Chip tone={tone}>{staging.isPending || (productionSignedIn && production.isPending) ? "Checking" : drift.text}</Chip>
          </span>
          {drift.kind === "behind" ? (
            <Link className="text-dense-sm font-semibold text-primary underline underline-offset-2" to="/platform/releases">
              Review a release
            </Link>
          ) : null}
        </div>
      </div>
    </li>
  )
}

function Jobs({ env }: { env: AdminEnv }) {
  const client = useQueryClient()
  const { toast } = useToast()
  const [expanded, setExpanded] = useState<string | null>(null)
  const { enabled: canChange, why } = controlsIn(env)
  const result = useQuery({
    queryKey: automationKeys.overview,
    queryFn: ({ signal }) => getAutomations(signal),
    refetchInterval: (query) => pollEvery(query.state.data, pageVisible()),
  })
  const put = (job: Job) => client.setQueryData<AutomationsOverview>(automationKeys.overview, (old) => withJob(old, job))

  const toggle = useMutation({
    mutationFn: ({ job, enabled }: { job: Job; enabled: boolean; undo: boolean }) => setJobEnabled(job, enabled, env),
    onSuccess: (saved, { enabled, undo }) => {
      put(saved)
      if (undo) return
      toast({
        title: `${saved.label} is ${enabled ? "on" : "off"}`,
        description: enabled ? "It runs on its schedule. What it finds waits in staging for you." : "It won't run until it's turned back on.",
        action: {
          label: "Undo",
          onClick: () => {
            const current = client.getQueryData<AutomationsOverview>(automationKeys.overview)?.jobs.find((job) => job.id === saved.id)
            const target = undoTarget(current, enabled)
            if (current && target) toggle.mutate({ job: current, enabled: target.enabled, undo: true })
          },
        },
      })
    },
    onError: (err) => {
      const current = jobChanged(err)
      if (current) {
        put(current)
        toast({ variant: "error", title: "Another admin changed this first", description: `${current.label} is now ${current.enabled ? "on" : "off"}. Nothing else changed.` })
        return
      }
      toast({ variant: "error", ...writeFailure(err) })
    },
  })

  const run = useMutation({
    mutationFn: (job: Job) => runJob(job.id, env),
    onSuccess: (_, job) => {
      toast({ title: `${job.label} is queued`, description: "Starts within a minute. Open its row to follow the report." })
      setExpanded(job.id)
      void client.invalidateQueries({ queryKey: automationKeys.overview })
    },
    onError: (err) => toast({ variant: "error", ...writeFailure(err) }),
  })

  return (
    <>
      <section aria-labelledby="automation-jobs" className="lm-rel-panel @container/jobs rounded-card">
        <header className="flex flex-wrap items-baseline justify-between gap-2 px-4 pb-2 pt-4">
          <h2 id="automation-jobs" className="m-0 text-dense-lg font-bold text-on-surface">
            Jobs
          </h2>
          <p className="m-0 text-dense-sm text-on-surface-variant">Runs in staging</p>
        </header>
        <QueryState
          query={result}
          skeleton={<ListSkeleton rows={5} />}
          error={{ heading: "We couldn't load the automations", body: adminLoadFailureMessage }}
          isEmpty={(data) => data.jobs.length === 0}
          empty={<p className="m-0 px-4 pb-4 text-body-sm text-on-surface-variant">No automations are set up yet.</p>}
        >
          {(data) => (
            <>
              <div aria-hidden className={cn("hidden border-t border-outline-variant px-2 py-2 text-dense-sm font-medium text-on-surface-variant", JOB_GRID)}>
                <span />
                <span>Automation</span>
                <span>Schedule</span>
                <span>Last run</span>
                <span>On</span>
                <span />
              </div>
              <ul aria-label="Automations" className="m-0 list-none border-t border-outline-variant p-0">
                {data.jobs.map((job) => (
                  <JobRow
                    key={job.id}
                    job={job}
                    why={canChange ? null : why}
                    busy={toggle.isPending || run.isPending}
                    expanded={expanded === job.id}
                    onExpand={() => setExpanded(expanded === job.id ? null : job.id)}
                    onSetEnabled={(target, enabled) => toggle.mutate({ job: target, enabled, undo: false })}
                    onRunNow={(target) => run.mutate(target)}
                  />
                ))}
                <DriftRow productionSignedIn={getSession("production") !== null} />
              </ul>
            </>
          )}
        </QueryState>
      </section>
      <AlertPanel env={env} why={canChange ? null : why} open={result.data?.alerts.open ?? 0} />
    </>
  )
}

/*
 * Platform admin: automations (plan Task 12). They live in staging, so every
 * read names staging whichever environment the tab is in; in production the
 * screen is read only. The tree remounts on an environment switch, so `env`
 * holds for this screen's life and every change is bound to it.
 */
export function Automations() {
  const env = activeEnv()
  const switchEnv = useEnvSwitch()
  const access = automationAccess({ adminHost: isAdminHost(), staging: getSession("staging") !== null })
  const switchButton = (
    <Button variant="primary" onClick={(event) => void switchEnv("staging", event.currentTarget)}>
      Switch to staging
    </Button>
  )
  return (
    <div className="flex flex-col gap-5">
      <Header />
      {access.kind === "off_host" ? (
        <p className="lm-rel-panel m-0 rounded-card p-5 text-body-md text-on-surface">
          Automations work only on the admin site.{" "}
          <a className="font-semibold text-primary underline underline-offset-2" href={ADMIN_SITE}>
            Open admin.lemelyig.com
          </a>
        </p>
      ) : access.kind === "sign_in" ? (
        <div className="lm-rel-panel flex flex-wrap items-center gap-3 rounded-card p-5">
          <p className="m-0 min-w-0 flex-1 text-body-md text-on-surface">{access.text}</p>
          {env !== "staging" ? switchButton : null}
        </div>
      ) : env === null ? null : (
        <>
          {env !== "staging" ? (
            <div role="note" className="lm-rel-panel flex flex-wrap items-center gap-3 rounded-card p-5">
              <p className="m-0 min-w-0 flex-1 text-body-md text-on-surface">You&rsquo;re in production, so this page is read only. Switch to staging to change automations.</p>
              {switchButton}
            </div>
          ) : null}
          <Jobs env={env} />
        </>
      )}
    </div>
  )
}
