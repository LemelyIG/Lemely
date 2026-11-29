/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useEffect, useRef } from "react"
import { useLocation } from "react-router-dom"
import { cn } from "@/lib/utils"
import { usePatchStudentProfile, useStudentProfile } from "@/lib/hooks/useMeApi"
import type { ExamZone } from "@/lib/meTypes"
import { FOCUS, ROW_PRESS } from "../gradeClass"

const EXAM_ZONES: ExamZone[] = ["1", "2", "3", "4", "5", "6", "uk"]

function zoneLabel(zone: ExamZone): string {
  return zone === "uk" ? "UK" : `Zone ${zone}`
}

const PILL = "min-h-11 rounded-full px-4 text-[14px] font-semibold disabled:opacity-60"

/**
 * The student's Cambridge administrative zone. Official exam dates differ by zone, and the calendar serves
 * nothing until one is chosen (`no_zone`), so the zone is asked for, never guessed. The calendar's
 * "Choose your zone" action links here with `#exam-zone`.
 */
export function ExamZoneCard({ className }: { className?: string }) {
  const profile = useStudentProfile()
  const patch = usePatchStudentProfile()
  const { hash } = useLocation()
  const ref = useRef<HTMLElement>(null)

  useEffect(() => {
    if (hash === "#exam-zone") ref.current?.scrollIntoView({ block: "start" })
  }, [hash])

  const current = profile.data?.profile.examZone ?? null
  const busy = profile.isPending || patch.isPending

  return (
    <section ref={ref} id="exam-zone" aria-labelledby="me-exam-zone" className={cn("grid scroll-mt-20 gap-2", className)}>
      <h2 id="me-exam-zone" className="py-1 text-[18px] font-extrabold tracking-[-0.01em] text-on-surface">
        Exam zone
      </h2>
      <p className="text-[13px] text-on-surface-variant">
        Your Cambridge administrative zone decides which exam dates you see. Check it with your exam centre, then
        choose it here.
      </p>
      {profile.isError ? (
        <button
          type="button"
          onClick={() => void profile.refetch()}
          className={cn("min-h-11 text-start text-[13px] font-semibold text-primary", FOCUS)}
        >
          Couldn't load your zone. Try again
        </button>
      ) : (
        <>
          <div role="group" aria-label="Administrative zone" aria-busy={profile.isPending} className="flex flex-wrap gap-2">
            {EXAM_ZONES.map((zone) => {
              const on = current === zone
              return (
                <button
                  key={zone}
                  type="button"
                  aria-pressed={on}
                  disabled={busy}
                  onClick={() => patch.mutate({ examZone: zone })}
                  className={cn(
                    PILL,
                    on ? "bg-primary text-on-primary" : "border border-outline-variant text-on-surface",
                    ROW_PRESS,
                    FOCUS,
                  )}
                >
                  {zoneLabel(zone)}
                </button>
              )
            })}
          </div>
          <div className="flex min-h-11 flex-wrap items-center gap-3">
            <span role="status" className="text-[13px] text-on-surface-variant">
              {patch.isPending
                ? "Saving…"
                : current
                  ? `Your zone: ${zoneLabel(current)}`
                  : profile.isPending
                    ? ""
                    : "No zone chosen yet."}
            </span>
            {current ? (
              <button
                type="button"
                disabled={patch.isPending}
                onClick={() => patch.mutate({ examZone: null })}
                className={cn("min-h-11 px-1 text-[13px] font-semibold text-primary disabled:opacity-60", FOCUS)}
              >
                Clear
              </button>
            ) : null}
          </div>
          {patch.isError ? (
            <p role="alert" className="text-[13px] text-error">
              Your zone could not be saved, so it is still as it was. Try again.
            </p>
          ) : null}
        </>
      )}
    </section>
  )
}
