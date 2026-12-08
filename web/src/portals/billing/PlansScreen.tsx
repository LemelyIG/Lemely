/* Hallmark · pre-emit critique: P3 H4 E4 S3 R5 V3 */
/* Thin route wrapper around PlansView: QueryState with the default failure sentence, a sr-visible h1 above both states. P/S are inherited from PlansView. */
import type { ReactNode } from "react"
import { useParams } from "react-router-dom"
import { PageHeaderSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { billingPaths, type BillingScope } from "@/lib/billingPaths"
import { isLiveSubscription } from "@/lib/billingFormat"
import type { Audience } from "@/lib/billingTypes"
import { useBillingSummary } from "@/lib/hooks/useBillingApi"
import { PlansView } from "./PlansView"
import { OwnAccountNote } from "@/components/acting/own-account-note"
import { ChildSwitcher } from "@/portals/parent/ChildSwitcher"

/*
 * Route wrappers around `PlansView`: which audience, whose account, and where "back to
 * billing" is. A parent buys student plans for a linked child (spec §2.1); the backend
 * re-checks the `parent_child_links` relationship on every checkout.
 */

function SignedInPlans({
  scope,
  audience,
  beneficiaryId,
  headTrailing,
}: {
  scope: BillingScope
  audience: Audience
  beneficiaryId: string | null
  /** Beside the h1 in every state (the parent's child switcher). */
  headTrailing?: ReactNode
}) {
  const summary = useBillingSummary(beneficiaryId)
  const paths = billingPaths(scope)
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-3">
        <h1 className="m-0 min-w-0 flex-[1_1_8rem] text-display-md text-on-surface">Plans and credits</h1>
        {headTrailing}
      </div>
      <QueryState
        query={summary}
        skeleton={<PageHeaderSkeleton />}
        error={{ heading: "Couldn't load your billing" }}
      >
        {(s) => (
          <>
            {beneficiaryId !== null && s.beneficiary.displayName ? (
              <p className="m-0 text-body-md text-on-surface-variant">Plans and credits for {s.beneficiary.displayName}.</p>
            ) : null}
            <PlansView
              audience={audience}
              beneficiaryId={beneficiaryId}
              paths={paths}
              currentTierId={isLiveSubscription(s.subscription?.status) ? (s.subscription?.tier.id ?? null) : null}
              hasLiveSubscription={isLiveSubscription(s.subscription?.status)}
              canManage={s.canManage}
              managedByName={s.managedByName}
              currentInterval={s.subscription?.tier.interval ?? null}
            />
          </>
        )}
      </QueryState>
    </div>
  )
}

export function StudentPlans() {
  return <SignedInPlans scope={{ role: "student" }} audience="student" beneficiaryId={null} />
}

export function TeacherPlans() {
  return (
    <>
      <OwnAccountNote />
      <SignedInPlans scope={{ role: "teacher" }} audience="teacher" beneficiaryId={null} />
    </>
  )
}

export function ParentChildPlans() {
  const { childId = "" } = useParams<{ childId: string }>()
  return (
    <SignedInPlans
      scope={{ role: "parent", childId }}
      audience="student"
      beneficiaryId={childId}
      headTrailing={<ChildSwitcher className="shrink-0" />}
    />
  )
}
