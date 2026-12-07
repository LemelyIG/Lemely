/* Hallmark · pre-emit critique: P4 H4 E4 S4 R5 V3 */
import { useState, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { MARKET_ATTRIBUTION, SETTINGS_FIELDS, marginRateLine, settingsBody, settingsNothingChanged, settingsValues, staleBlock, trimDecimal } from "@/lib/adminRatesModel"
import { useBillingSettings, useUpdateBillingSettings } from "@/lib/hooks/useAdminBillingApi"
import type { BillingSettings } from "@/lib/billingTypes"
import { ChangedBy, MarketNote, Section } from "./CataloguePanels"
import { ReasonedFormDialog } from "./ReasonedFormDialog"

/* Billing rules (UD-13): the few numbers that steer billing and were once constants. Values are
 * read-only until Edit; a save sends only what changed, with the version that was read. */

const n = (v: number) => new Intl.NumberFormat("en-US").format(v)
const plural = (v: number, word: string) => `${n(v)} ${word}${v === 1 ? "" : "s"}`

function Rule({ label, note, children }: { label: string; note?: ReactNode; children: ReactNode }) {
  return (
    <div>
      <dt className="text-on-surface-variant">{label}</dt>
      <dd className="m-0 text-data-md">{children}</dd>
      {note ? <dd className="m-0">{note}</dd> : null}
    </div>
  )
}

/** With an override, the market rate sits beside it. Without one the line above is the market rate, so only its credit is left. */
function RateNote({ s }: { s: BillingSettings }) {
  if (s.marginEgpPerUsd !== null) return <MarketNote reference={s.marketReference} yours={s.marginEgpPerUsd} />
  if (!s.marketReference || s.effectiveEgpPerUsdSource !== "market") return null
  return (
    <div className="mt-1 text-body-sm text-on-surface-variant">
      <a href={MARKET_ATTRIBUTION.href} target="_blank" rel="noopener noreferrer" className="w-fit text-body-sm underline underline-offset-2">
        {MARKET_ATTRIBUTION.text}
      </a>
    </div>
  )
}

function Values({ s }: { s: BillingSettings }) {
  return (
    <div className="flex flex-col gap-3">
      <dl className="m-0 grid gap-x-8 gap-y-4 text-body-sm sm:grid-cols-2 xl:grid-cols-3">
        <Rule label="Credit validity">{plural(s.creditValidityMonths, "month")}</Rule>
        <Rule label="Grace period">{plural(s.graceDays, "day")}</Rule>
        <Rule label="Price-change notice">{plural(s.priceChangeNoticeDays, "day")}</Rule>
        <Rule label="Extra-seat ceiling">{plural(s.maxExtraSeats, "seat")}</Rule>
        <Rule label="EGP per USD" note={<RateNote s={s} />}>
          {marginRateLine(s)}
        </Rule>
        <Rule label="Code execution">
          {s.codeExecutionUsdPerHour === null ? "Built-in rate" : `$${trimDecimal(s.codeExecutionUsdPerHour)} per container hour`}
        </Rule>
      </dl>
      <ChangedBy at={s.updatedAt} by={s.updatedBy} />
    </div>
  )
}

export function BillingRules({ saved }: { saved: (what: string) => () => void }) {
  const query = useBillingSettings()
  const update = useUpdateBillingSettings()
  // The row the dialog was opened on: its version and its diff baseline stay fixed while the
  // section refetches, so typed values never go out under a newer version.
  const [editing, setEditing] = useState<BillingSettings | null>(null)
  const current = query.data

  return (
    <Section
      title="Billing rules"
      hint="Apply from the moment you save. Credits and payments already made keep the terms they had."
      action={
        current ? (
          <Button variant="secondary" onClick={() => setEditing(current)} aria-label="Edit billing rules">
            Edit
          </Button>
        ) : null
      }
    >
      <QueryState query={query} skeleton={<ListSkeleton rows={2} />} error={{ heading: "Couldn't load the billing rules", compact: true }}>
        {(s) => (
          <>
            <Values s={s} />
            {editing ? (
              <ReasonedFormDialog
                key={editing.version}
                open
                onClose={() => setEditing(null)}
                title="Billing rules"
                fields={SETTINGS_FIELDS}
                initial={settingsValues(editing)}
                submitLabel="Save rules"
                mutation={update}
                toBody={(v, r) => settingsBody(v, r, editing)}
                check={(v) => settingsNothingChanged(v, editing)}
                blocked={staleBlock(update.error)}
                reload="Reload this page"
                onSaved={saved("Saved the billing rules.")}
              />
            ) : null}
          </>
        )}
      </QueryState>
    </Section>
  )
}
