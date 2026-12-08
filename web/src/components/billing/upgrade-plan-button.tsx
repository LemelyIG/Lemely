/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link, useLocation } from "react-router-dom"
import { ArrowCircleUp } from "@phosphor-icons/react"
import { SHELL_BUTTON_OUTLINE } from "@/components/shell/shellStyles"
import { useBillingSummary } from "@/lib/hooks/useBillingApi"
import { billingPaths } from "@/lib/billingPaths"
import type { BillingSummary } from "@/lib/billingTypes"
import { cn } from "@/lib/utils"

/** A held plan that still grants access: these users are not offered an upgrade in the bar. */
const PAID_STATUSES = new Set(["active", "past_due"])

/** Free = no paid personal subscription, and the caller may buy (not managed by a parent or lead). */
function isFreeAccount(summary: BillingSummary | undefined): boolean {
  if (!summary?.canManage) return false
  return !summary.subscription || !PAID_STATUSES.has(summary.subscription.status)
}

/** Top-bar "Upgrade plan" for free students and teachers. Icon-only on phones, labelled for screen readers. */
export function UpgradePlanButton({ role, className }: { role: "student" | "teacher"; className?: string }) {
  const { data } = useBillingSummary()
  const { pathname } = useLocation()
  const to = billingPaths({ role }).plans
  if (!isFreeAccount(data) || pathname === to) return null
  return (
    <Link
      to={to}
      className={cn(
        SHELL_BUTTON_OUTLINE,
        "max-sm:w-9 max-sm:justify-center max-sm:px-0 max-sm:pointer-coarse:w-11",
        className,
      )}
    >
      <ArrowCircleUp size={18} weight="bold" aria-hidden="true" />
      <span className="max-sm:sr-only">Upgrade plan</span>
    </Link>
  )
}
