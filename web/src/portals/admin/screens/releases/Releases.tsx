/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { activeEnv, isAdminHost } from "@/lib/adminEnv"
import { getSession } from "@/lib/auth/storage"
import { useProfile } from "@/lib/hooks/useMeApi"
import { ElevatedChip } from "../../confirm/ElevatedChip"
import { useEnvSwitch } from "../../environment/useEnvSwitch"
import { ReleaseBuilder } from "./ReleaseBuilder"
import { ReleaseHistory } from "./ReleaseHistory"
import { RollbackDialog } from "./RollbackDialog"
import { releaseAccess, type HistoryAction } from "./releaseModel"
import "./releases.css"

const ADMIN_SITE = "https://admin.lemelyig.com/platform/releases"

function Header({ production }: { production: boolean }) {
  return (
    <header className="flex flex-wrap items-end gap-x-6 gap-y-3">
      <div className="min-w-0 flex-1 basis-80">
        <h1 className="text-display-lg text-on-surface">Releases</h1>
        <p className="max-w-prose text-body-md text-on-surface-variant">
          Staging is the draft. A release copies the datasets you pick into production, where students see them. Every release can be rolled back.
        </p>
      </div>
      {production ? <ElevatedChip /> : null}
    </header>
  )
}

/*
 * Platform admin: releases from staging to production (plan Task 12). The
 * whole tree remounts on an environment switch (`AdminRoot`), so `env` holds
 * for this screen's life. It reads both environments, each named explicitly.
 */
export function Releases() {
  const env = activeEnv()
  const switchEnv = useEnvSwitch()
  const { data: profile } = useProfile()
  const adminName = profile ? (profile.displayName ?? profile.email.split("@")[0]) : "your account"
  const [action, setAction] = useState<HistoryAction | null>(null)
  // One confirmation at a time: a release out locks the history, an open rollback locks releasing.
  const [releasing, setReleasing] = useState(false)
  const [rollingBack, setRollingBack] = useState(false)
  const access = releaseAccess({
    adminHost: isAdminHost(),
    signedIn: { staging: getSession("staging") !== null, production: getSession("production") !== null },
  })

  return (
    <div className="flex flex-col gap-5">
      <Header production={env === "production"} />
      {access.kind === "off_host" ? (
        <p className="lm-rel-panel m-0 rounded-card p-5 text-body-md text-on-surface">
          Releases work only on the admin site.{" "}
          <a className="font-semibold text-primary underline underline-offset-2" href={ADMIN_SITE}>
            Open admin.lemelyig.com
          </a>
        </p>
      ) : access.kind === "sign_in" ? (
        <div className="lm-rel-panel flex flex-wrap items-center gap-3 rounded-card p-5">
          <p className="m-0 min-w-0 flex-1 text-body-md text-on-surface">{access.text}</p>
          <Button variant="primary" onClick={(event) => void switchEnv(access.env, event.currentTarget)}>
            Switch to {access.env}
          </Button>
        </div>
      ) : env === null ? null : (
        <>
          <ReleaseBuilder env={env} adminName={adminName} locked={rollingBack} onBusy={setReleasing} />
          <ReleaseHistory env={env} locked={releasing || action !== null} onAction={setAction} />
          {action ? <RollbackDialog key={`${action.op} ${action.target}`} env={env} action={action} adminName={adminName} onBusy={setRollingBack} onClose={() => setAction(null)} /> : null}
        </>
      )}
    </div>
  )
}
