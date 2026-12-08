/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CheckCircle, Users, WarningCircle, XCircle } from "@phosphor-icons/react"
import type { ReleaseCheck, ReleasePreview } from "@/lib/adminRelease"

const LEVEL: Record<ReleaseCheck["level"], { word: string; icon: typeof CheckCircle; className: string }> = {
  ok: { word: "Passed", icon: CheckCircle, className: "text-success-text" },
  warning: { word: "Warning", icon: WarningCircle, className: "text-on-tertiary-container" },
  error: { word: "Failed", icon: XCircle, className: "text-error" },
}

/** The server's checks, each with its word as well as its colour, and who the release reaches. */
export function ReleaseChecks({ preview, highAnomalies }: { preview: Pick<ReleasePreview, "checks" | "impact">; highAnomalies?: number }) {
  const { students, subjects } = preview.impact
  // The anomaly finder's high findings warn; they never block a release.
  const anomalies: ReleaseCheck | null =
    highAnomalies === undefined
      ? null
      : highAnomalies > 0
        ? { code: "anomalies_high", level: "warning", count: 0, message: `${highAnomalies.toLocaleString("en-GB")} high-severity ${highAnomalies === 1 ? "anomaly" : "anomalies"} open in staging` }
        : { code: "anomalies_high", level: "ok", count: 0, message: "No high-severity anomalies in staging" }
  const checks = anomalies === null ? preview.checks : [...preview.checks, anomalies]
  return (
    <div className="flex flex-col gap-3">
      <ul aria-label="Checks" className="m-0 grid list-none gap-2 p-0 shell-md:grid-cols-2">
        {checks.map((check) => {
          const { word, icon: Glyph, className } = LEVEL[check.level]
          return (
            <li key={check.code} className="flex items-start gap-2 text-body-sm text-on-surface">
              <Glyph size={18} weight="fill" aria-hidden className={`mt-px flex-none ${className}`} />
              <span>
                <span className="font-semibold">{word}:</span> {check.message}
                {check.count > 0 && check.level !== "ok" ? <span className="tabular-nums"> ({check.count.toLocaleString("en-GB")})</span> : null}
              </span>
            </li>
          )
        })}
      </ul>
      <p className="m-0 flex items-center gap-2 text-body-sm text-on-surface-variant">
        <Users size={18} aria-hidden />
        <span>
          About <span className="font-mono font-bold tabular-nums text-on-surface">{students.toLocaleString("en-GB")}</span> {students === 1 ? "student takes" : "students take"}{" "}
          {subjects === 1 ? "this subject" : `these ${subjects.toLocaleString("en-GB")} subjects`}.
        </span>
      </p>
    </div>
  )
}
