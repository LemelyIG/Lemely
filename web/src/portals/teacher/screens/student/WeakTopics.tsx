/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { SectionTitle } from "../../papers/components/SectionTitle"
import type { WeakTopicModel } from "../../papers/studentDetailViewModel"

/** The topics that cost this student the most marks, each with a way to practise it (frame S4, S7). */
export function WeakTopics({ items, hint }: { items: WeakTopicModel[]; hint?: string }) {
  return (
    <section className="grid content-start gap-2.5 rounded-[24px] bg-surface-container-lowest px-5 py-[18px] shadow-[inset_0_0_0_1px_var(--color-outline-variant)]">
      <SectionTitle title="Weak topics" hint="by marks lost" />
      {items.length === 0 ? (
        <p className="text-[13.5px] text-on-surface-variant">No weak topics yet.</p>
      ) : (
        <ul className="grid">
          {items.map((w, i) => (
            <li key={w.topic} className={i ? "shadow-[0_-1px_0_var(--color-outline-variant)]" : ""}>
              <div className="grid grid-cols-[76px_minmax(0,1fr)] items-center gap-x-3.5 gap-y-2 px-1.5 py-2.5 md:grid-cols-[76px_minmax(0,1fr)_auto]">
                <span className="grid justify-items-center rounded-[14px] bg-error-container px-1 py-2 text-on-error-container">
                  <b className="font-display text-[24px] leading-none font-extrabold tabular-nums">{w.lost}</b>
                  <small className="text-[10.5px] font-semibold">marks</small>
                </span>
                <div className="min-w-0">
                  <b className="block text-[15px] font-bold">{w.topic}</b>
                  <div className="text-[13px] text-on-surface-variant">{w.evidence}</div>
                </div>
                <Link
                  to="/teacher/quizzes?new=1"
                  className="col-start-2 inline-flex min-h-11 items-center justify-self-start rounded-[14px] bg-primary-container px-3 text-[13px] font-bold text-on-primary-container transition-colors hover:bg-primary-container/70 md:col-start-auto"
                >
                  Assign practice
                </Link>
              </div>
            </li>
          ))}
        </ul>
      )}
      {hint ? <p className="text-[13.5px] text-on-surface-variant">{hint}</p> : null}
    </section>
  )
}
