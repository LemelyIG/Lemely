/* Hallmark · pre-emit critique: P3 H4 E3 S4 R4 V3 */
/*
 * L11 · Emails settings (SB frame FM). The weekly summary switches per child
 * and subject, and the instant emails a parent can switch on (opt-in, off by default). The weekly
 * switch lives only here, never on the dashboard. Each switch saves on press
 * with one key (N6); a failure names its row (N5) and the switch reverts,
 * because the PUT is atomic and the cache keeps the old value. One failure is
 * said on the page instead: a weekly save for a child who is not linked. Its
 * rows are stale and the reload drops them, so a sentence on the row would go
 * with it.
 */
import { useRef, useState } from "react"
import { EnvelopeSimple, Info, Lightning } from "@phosphor-icons/react"
import { GhostRows } from "@/components/redesign"
import { QueryState } from "@/components/ui/query-state"
import { useProfile } from "@/lib/hooks/useMeApi"
import { useNotificationPreferences, useUpdateNotificationPreferences } from "@/lib/hooks/useNotificationPrefsApi"
import {
  instantEmailUpdate,
  weeklySummaryUpdate,
  type NotificationPreferences,
  type NotificationPreferencesUpdate,
} from "@/lib/notificationPrefs"
import { settingsLoadFailureMessage } from "@/lib/settingsOutcome"
import { EmailRow } from "./emails/EmailRow"
import { emailsView, rowChecked, saveFailure } from "./model/emailsModel"
import { runGuardedSave } from "./model/pendingSaves"
import { ParentPageHead } from "./shared/ParentPageHead"
import { SubjectDot } from "./shared/SubjectDot"
import { subjectTone } from "./model/topicCopy"

const H2 = "m-0 mb-1 text-lg font-extrabold tracking-[-0.01em] text-on-surface"

/** `weeklyChildName` is the child a weekly switch belongs to; null for a switch that names no child. */
type Save = (key: string, next: boolean, body: NotificationPreferencesUpdate, weeklyChildName: string | null) => void

export function Emails() {
  const prefs = useNotificationPreferences()
  const update = useUpdateNotificationPreferences()
  const { data: profile } = useProfile()
  const inflight = useRef(new Set<string>())
  const [pending, setPending] = useState<Map<string, boolean>>(new Map())
  const [errors, setErrors] = useState<Map<string, string>>(new Map())
  const [notice, setNotice] = useState<string | null>(null)

  const save: Save = (key, next, body, weeklyChildName) =>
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
        const failure = saveFailure(error, weeklyChildName)
        if (failure.row !== null) {
          const message = failure.row
          setErrors((m) => new Map(m).set(key, message))
        }
        if (failure.notice !== null) {
          // The child's rows are stale: say why on the page, then reload them away.
          setNotice(failure.notice)
          void prefs.refetch()
        }
      },
      onSettled: () =>
        setPending((m) => {
          const copy = new Map(m)
          copy.delete(key)
          return copy
        }),
    })

  return (
    <EmailsView prefs={prefs} email={profile?.email} notice={notice} pending={pending} errors={errors} onSave={save} />
  )
}

/** The screen without its state, so the notice can be drawn beside any set of rows. */
export function EmailsView({
  prefs,
  email,
  notice,
  pending,
  errors,
  onSave,
}: {
  prefs: ReturnType<typeof useNotificationPreferences>
  email: string | undefined
  /** A sentence that must outlive a reload of the rows below it. */
  notice: string | null
  pending: ReadonlyMap<string, boolean>
  errors: ReadonlyMap<string, string>
  onSave: Save
}) {
  return (
    <div className="mx-auto flex w-full max-w-[640px] flex-col gap-6">
      <ParentPageHead title="Emails" sub={email} repeatsTitle />
      {notice ? (
        <p role="status" className="m-0 flex items-start gap-2.5 rounded-md bg-surface-container-low p-4 text-dense-lg leading-[1.4] font-medium text-on-surface">
          <Info size={18} weight="fill" aria-hidden="true" className="mt-px shrink-0 text-on-surface-variant" />
          <span>{notice}</span>
        </p>
      ) : null}
      {prefs.status === "error" ? <h2 className="sr-only">We couldn’t load your email settings</h2> : null}
      <QueryState
        query={prefs}
        skeleton={<div aria-busy="true" aria-label="Loading email settings"><GhostRows rows={4} withLeading /></div>}
        error={{ heading: "We couldn’t load your email settings", body: settingsLoadFailureMessage }}
      >
        {(data: NotificationPreferences) => {
          const view = emailsView(data)
          return <>
      {view.weekly?.length === 0 ? (
        <p className="m-0 text-dense-lg leading-[1.4] font-medium text-on-surface-variant">Weekly email choices appear here once your child has a subject on Lemely.</p>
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
                onChange={(next) =>
                  onSave(row.key, next, weeklySummaryUpdate(row.childId, row.subjectCode, next), group.childName)
                }
              />
            ))}
          </ul>
        </section>
      ))}
      {view && view.rightAway.length > 0 ? (
        <section className="grid" aria-label="Right away">
          <h2 className={H2}>Right away</h2>
          <ul className="m-0 list-none p-0">
            {view.rightAway.map((row) => (
              <EmailRow
                key={row.key}
                icon={<Lightning size={18} aria-hidden="true" />}
                label={row.label}
                switchLabel={row.label}
                sub={row.sub}
                checked={rowChecked(row, pending)}
                busy={pending.has(row.key)}
                error={errors.get(row.key) ?? null}
                onChange={(next) => onSave(row.key, next, instantEmailUpdate(row.kind, next), null)}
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
