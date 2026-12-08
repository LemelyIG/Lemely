/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { lazy, Suspense } from "react"

// Lazy so the billing client stays out of the entry chunk's budget (check:bundle).
const UpgradePlanButton = lazy(() =>
  import("./upgrade-plan-button").then((m) => ({ default: m.UpgradePlanButton })),
)

export function LazyUpgradePlanButton({ role }: { role: "student" | "teacher" }) {
  return (
    <Suspense fallback={null}>
      <UpgradePlanButton role={role} />
    </Suspense>
  )
}
