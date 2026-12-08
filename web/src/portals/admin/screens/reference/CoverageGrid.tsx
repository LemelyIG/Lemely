/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { COVERAGE_STATES, type Coverage, type CoverageCell } from "@/lib/adminReference"
import { cn } from "@/lib/utils"
import { cellText, countStates, COVERAGE_LABEL } from "./referenceModel"

const LEGEND: Record<(typeof COVERAGE_STATES)[number], string> = {
  loaded: "Every expected row is live",
  ready: "Complete once drafts are live",
  missing: "Expected rows are not here",
  not_expected: "Not due yet",
  not_offered: "Not offered",
}

const CELL = "lm-ref-cell flex min-h-[46px] w-full min-w-[84px] flex-col items-center justify-center gap-0.5 rounded-chip px-1"

function Cell({ subject, cell, onOpen }: { subject: { code: string; name: string }; cell: CoverageCell; onOpen: (subject: string, session: string) => void }) {
  const label = COVERAGE_LABEL[cell.state]
  const inner = (
    <>
      <span className="font-mono text-[12px] font-bold leading-none tabular-nums">{cellText(cell)}</span>
      <span className="text-[11px] leading-none">{label}</span>
    </>
  )
  if (cell.state === "not_expected" || cell.state === "not_offered") {
    return (
      <div className={CELL} data-state={cell.state}>
        {inner}
      </div>
    )
  }
  return (
    <button
      type="button"
      data-state={cell.state}
      aria-label={`${subject.code} ${subject.name}, ${cell.session}: ${label}, ${cell.have} of ${cell.expected}. Show rows`}
      onClick={() => onOpen(subject.code, cell.session)}
      className={cn(CELL, "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary")}
    >
      {inner}
    </button>
  )
}

function Stat({ value, label, alarming }: { value: string; label: string; alarming?: boolean }) {
  return (
    // The term comes first, as a description list needs; the figure still reads on top.
    <div className="flex flex-col-reverse rounded-button bg-surface-container px-3.5 py-3">
      <dt className="text-dense-sm text-on-surface-variant">{label}</dt>
      <dd className={cn("m-0 font-mono text-[20px] font-extrabold leading-tight tabular-nums", alarming ? "text-error" : "text-on-surface")}>{value}</dd>
    </div>
  )
}

export function CoverageGrid({ coverage, onOpen }: { coverage: Coverage; onOpen: (subject: string, session: string) => void }) {
  const { sessions, subjects } = coverage
  const counts = countStates(subjects)
  const due = counts.loaded + counts.ready + counts.missing
  return (
    <div className="flex flex-col gap-4 px-4 pb-4 pt-1">
      <dl className="m-0 grid gap-3 shell-sm:grid-cols-3">
        <Stat value={String(counts.missing)} label="sessions with rows missing" alarming={counts.missing > 0} />
        <Stat value={String(counts.ready)} label="sessions ready to go live" />
        <Stat value={due === 0 ? "–" : `${Math.round((counts.loaded / due) * 100)}%`} label="of expected sessions loaded" />
      </dl>
      <div
        role="region"
        aria-label="Coverage by subject and session"
        tabIndex={0}
        className="-mx-1 overflow-x-auto overscroll-x-contain px-1 py-1 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
      >
        <table className="border-separate border-spacing-[6px]">
          <thead>
            <tr>
              <th scope="col" className="lm-ref-pin z-base text-start">
                <span className="sr-only">Subject</span>
              </th>
              {sessions.map((session) => (
                <th key={session} scope="col" className="px-1 pb-1 text-center font-mono text-[12px] font-medium text-on-surface-variant">
                  {session}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {subjects.map((subject) => {
              const cells = new Map(subject.cells.map((cell) => [cell.session, cell]))
              return (
                <tr key={subject.code}>
                  <th scope="row" className="lm-ref-pin z-base w-[170px] min-w-28 pe-2 text-start">
                    <span className="block font-mono text-dense-lg font-bold tabular-nums text-on-surface">{subject.code}</span>
                    <span className="block max-w-28 text-dense-sm font-normal text-on-surface-variant shell-sm:max-w-40">{subject.name}</span>
                  </th>
                  {sessions.map((session) => {
                    const cell = cells.get(session) ?? { session, state: "not_offered" as const, have: 0, expected: 0 }
                    return (
                      <td key={session} className="p-0">
                        <Cell subject={subject} cell={cell} onOpen={onOpen} />
                      </td>
                    )
                  })}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-2 text-dense-sm text-on-surface-variant">
        <ul className="m-0 flex list-none flex-wrap gap-x-4 gap-y-2 p-0">
          {COVERAGE_STATES.map((state) => (
            <li key={state} className="flex items-center gap-1.5">
              <span aria-hidden data-state={state} className="lm-ref-cell size-3 flex-none rounded-[4px]" />
              <span>
                <b className="font-semibold text-on-surface">{COVERAGE_LABEL[state]}</b>
                {LEGEND[state] === COVERAGE_LABEL[state] ? null : `: ${LEGEND[state].toLowerCase()}`}
              </span>
            </li>
          ))}
        </ul>
        <p className="ms-auto">Pick a session to see its rows</p>
      </div>
    </div>
  )
}
