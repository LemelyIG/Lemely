/* Hallmark · pre-emit critique: P3 H4 E3 S4 R4 V3 */
/*
 * L11 · Emails settings (SB frame FM). The weekly summary switches per child
 * and subject, and the in-app alert a parent actually receives. The weekly
 * switch lives only here, never on the dashboard. Each switch saves on press
 * with one key (N6); a failure names its row (N5) and the switch reverts,
 * because the PUT is atomic and the cache keeps the old value.
 */
import { useRef, useState } from "react"
import { ApiError } from "@/lib/api"
import { ChatTeardrop, EnvelopeSimple } from "@phosphor-icons/react"
import { GhostRows } from "@/components/redesign"
import { QueryState } from "@/components/ui/query-state"
import { useProfile } from "@/lib/hooks/useMeApi"
import { useNotificationPreferences, useUpdateNotificationPreferences } from "@/lib/hooks/useNotificationPrefsApi"
import { weeklySummaryUpdate, type NotificationPreferencesUpdate } from "@/lib/notificationPrefs"
import { settingsLoadFailureMessage, settingsSaveFailureMessage } from "@/lib/settingsOutcome"
import { EmailRow } from "./emails/EmailRow"
import { emailsView, rowChecked } from "./model/emailsModel"
import { runGuardedSave } from "./model/pendingSaves"
import { ParentPageHead } from "./shared/ParentPageHead"
import { SubjectDot } from "./shared/SubjectDot"
import { subjectTone } from "./model/topicCopy"

const H2 = "m-0 mb-1 text-lg font-extrabold tracking-[-0.01em] text-on-surface"

export function Emails() {
  const prefs = useNotificationPreferences()
  const update = useUpdateNotificationPreferences()
  const { data: profile } = useProfile()
  const inflight = useRef(new Set<string>())
  const [pending, setPending] = useState<Map<string, boolean>>(new Map())
  const [errors, setErrors] = useState<Map<string, string>>(new Map())

  const save = (key: string, next: boolean, body: NotificationPreferencesUpdate) =>
    void runGuardedSave(inflight.current, key, () => update.mutateAsync(body), {
      onStart: () => {
        setPending((m) => new Map(m).set(key, next))
        setErrors((m) => {
          const copy = new Map(m)
          copy.delete(key)
          return copy
        })
      },
      onError: (error) => {
        setErrors((m) => new Map(m).set(key, settingsSaveFailureMessage(error)))
        // A 404 means a child on screen is no longer linked: drop the stale rows.
        if (error instanceof ApiError && error.status === 404) void prefs.refetch()
      },
      onSettled: () =>
        setPending((m) => {
          const copy = new Map(m)
          copy.delete(key)
          return copy
        }),
    })

  return (
    <div className="mx-auto flex w-full max-w-[640px] flex-col gap-6">
      <ParentPageHead title="Emails" sub={profile?.email} repeatsTitle />
      {prefs.status === "error" ? <h2 className="sr-only">We couldn’t load your email settings</h2> : null}
      <QueryState
        query={prefs}
        skeleton={<div aria-busy="true" aria-label="Loading email settings"><GhostRows rows={4} withLeading /></div>}
        error={{ heading: "We couldn’t load your email settings", body: settingsLoadFailureMessage }}
      >
        {(data) => {
          const view = emailsView(data)
          return <>
      {view.weekly?.length === 0 ? (
        <p className="m-0 text-dense-lg leading-[1.4] font-medium text-on-surface-variant">Weekly summaries start once your child has a subject on Lemely.</p>
      ) : null}
      {view?.weekly?.map((group) => (
        <section key={group.childId} className="grid" aria-label={group.heading}>
          <h2 className={H2}>{group.heading}</h2>
          <ul className="m-0 list-none p-0">
            {group.rows.map((row, i) => (
              <EmailRow
                key={row.key}
                icon={<EnvelopeSimple size={18} aria-hidden="true" />}
                label={
                  <span className="inline-flex items-center gap-1.5">
                    <SubjectDot tone={subjectTone(i)} />
                    {row.label}
                  </span>
                }
                switchLabel={`Weekly ${row.label} email for ${group.childName}`}
                sub={row.sub}
                checked={rowChecked(row, pending)}
                busy={pending.has(row.key)}
                error={errors.get(row.key) ?? null}
                onChange={(next) => save(row.key, next, weeklySummaryUpdate(row.childId, row.subjectCode, next))}
              />
            ))}
          </ul>
        </section>
      ))}
      {view && view.rightAway.length > 0 ? (
        <section className="grid" aria-label="Alerts in the app">
          <h2 className={H2}>Alerts in the app</h2>
          <ul className="m-0 list-none p-0">
            {view.rightAway.map((row) => (
              <EmailRow
                key={row.key}
                icon={<ChatTeardrop size={18} aria-hidden="true" />}
                label={row.label}
                switchLabel={row.label}
                sub={row.sub}
                checked={rowChecked(row, pending)}
                busy={pending.has(row.key)}
                error={errors.get(row.key) ?? null}
                onChange={(next) => save(row.key, next, { [row.key]: next })}
              />
            ))}
          </ul>
        </section>
      ) : null}
          </>
        }}
      </QueryState>
    </div>
  )
}
