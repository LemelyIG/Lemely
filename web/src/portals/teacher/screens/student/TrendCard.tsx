/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useLayoutEffect, useRef, useState } from "react"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { GradeChip } from "../../papers/components/GradeChip"
import {
  activeSubjectCode,
  trendChartSize,
  trendDomain,
  type SubjectRowModel,
  type TrendModel,
} from "../../papers/studentDetailViewModel"

function TrendSvg({ model, width, height, label }: { model: TrendModel; width: number; height: number; label: (iso: string) => string }) {
  const pts = model.points
  const { lo, hi } = trendDomain(model)
  const x = (i: number) => 30 + (i * (width - 60)) / Math.max(1, pts.length - 1)
  const y = (v: number) => height - 26 - ((Math.min(100, Math.max(0, v)) - lo) / (hi - lo)) * (height - 46)
  return (
    <svg className="w-full" style={{ height }} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={model.ariaLabel}>
      {model.gradeLine ? (
        <>
          <line x1={30} x2={width - 30} y1={y(model.gradeLine.pct)} y2={y(model.gradeLine.pct)} stroke="var(--color-grade-b)" strokeDasharray="4 5" strokeWidth={1.5} />
          <text x={30} y={y(model.gradeLine.pct) - 7} className="fill-on-surface-variant font-mono text-xs">{model.gradeLine.label}</text>
        </>
      ) : null}
      <polyline fill="none" stroke="var(--color-primary)" strokeWidth={3} strokeLinejoin="round" points={pts.map((p, i) => `${x(i)},${y(p.pct)}`).join(" ")} />
      {pts.map((p, i) => (
        <g key={`${p.x}-${i}`}>
          <circle cx={x(i)} cy={y(p.pct)} r={i === pts.length - 1 ? 5.5 : 3.5} fill="var(--color-primary)" />
          <text x={x(i)} y={height - 6} textAnchor="middle" className="fill-on-surface-variant font-mono text-xs">{label(p.x)}</text>
        </g>
      ))}
      {model.last !== null && pts.length ? (
        <text x={x(pts.length - 1)} y={y(model.last) - 12} textAnchor="middle" className="fill-primary font-mono text-xs font-bold">{model.last}%</text>
      ) : null}
    </svg>
  )
}

/** The dashed ghost line behind "One more paper draws the trend." Two widths, as the real chart has. */
function GhostTrend({ width, height, points, dot }: { width: number; height: number; points: string; dot: [number, number] }) {
  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="w-full" style={{ height }} aria-hidden="true">
      <polyline fill="none" stroke="var(--color-outline)" strokeWidth={3} strokeDasharray="8 8" points={points} />
      <circle cx={dot[0]} cy={dot[1]} r={6} fill="var(--color-primary)" />
    </svg>
  )
}

/**
 * The trend line drawn at the width it is shown at, so its axis labels keep their set 12px. A fixed viewBox scaled
 * into a narrower column shrank them to about 8px at 1280. The line redraws as the column resizes. The column is
 * measured in a layout effect, before the first paint, so no frame is drawn at a guessed width; the size decision
 * itself is `trendChartSize`.
 */
function TrendChart({
  model,
  monthLabel,
  dateLabel,
}: {
  model: TrendModel
  monthLabel: (iso: string) => string
  dateLabel: (iso: string) => string
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [measured, setMeasured] = useState<number | null>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => setMeasured(Math.round(el.getBoundingClientRect().width))
    measure()
    if (typeof ResizeObserver === "undefined") return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  const { width, height } = trendChartSize(measured)
  return (
    <div ref={ref}>
      <TrendSvg model={model} width={width} height={height} label={monthLabel} />
      {/* The wrapper is visually hidden, not the table: a table-display element does not shrink to a 1px box. */}
      <div className="sr-only">
        <table>
          <caption>Percentage per paper</caption>
          <thead><tr><th>Date</th><th>Percentage</th></tr></thead>
          <tbody>{model.points.map((p, i) => <tr key={`${p.x}-${i}`}><td>{dateLabel(p.x)}</td><td>{p.pct}%</td></tr>)}</tbody>
        </table>
      </div>
    </div>
  )
}

/**
 * The subject grades with a subject switch on the left and the percentage trend of the chosen subject on the
 * right (frame S4). A subject with fewer than two papers draws no line: a ghost trend and one plain sentence
 * stand in (Z_student_sparse). The chart is `role="img"`; a visually hidden table carries the same points.
 */
export function TrendCard({
  subjects,
  trendFor,
  monthLabel,
  dateLabel = monthLabel,
  sparseName,
}: {
  subjects: SubjectRowModel[]
  trendFor: (code: string) => TrendModel
  /** A point's label on the chart axis. */
  monthLabel: (iso: string) => string
  /** A point's date in the hidden table. Defaults to the axis label. */
  dateLabel?: (iso: string) => string
  sparseName?: string
}) {
  const [chosen, setChosen] = useState(subjects[0]?.code ?? "")
  // A refresh can drop the subject the teacher had picked; fall back to the first instead of drawing nothing.
  const code = activeSubjectCode(subjects, chosen)
  const model = trendFor(code)
  return (
    <section className="grid items-center gap-6 rounded-card bg-surface-container-lowest px-5 py-[18px] shadow-[inset_0_0_0_1px_var(--color-outline-variant)] xl:grid-cols-[240px_minmax(0,1fr)]">
      <div className="grid content-center gap-3 max-xl:flex max-xl:flex-wrap max-xl:gap-[18px]">
        {subjects.map((s, i) => (
          <div key={s.code} className="flex items-center gap-3">
            <GradeChip grade={s.grade} size={i === 0 ? "lg" : "md"} />
            <div>
              <div className="text-md font-bold">{s.name}</div>
              <div className="font-mono text-xs font-semibold text-on-surface-variant">{s.line}</div>
            </div>
          </div>
        ))}
        {subjects.length > 1 ? (
          <ToggleGroup
            type="single"
            value={code}
            onValueChange={(v) => v && setChosen(v)}
            aria-label="Subject"
            className="inline-flex justify-self-start rounded-xl bg-surface-container p-[3px]"
          >
            {subjects.map((s) => (
              <ToggleGroupItem
                key={s.code}
                value={s.code}
                className="min-h-11 rounded-row px-3 text-dense font-bold text-on-surface-variant motion-safe:transition-colors motion-safe:duration-150 data-[state=on]:bg-surface-container-lowest data-[state=on]:text-primary data-[state=on]:shadow-xs md:min-h-0 md:py-1.5"
              >
                {s.name}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        ) : null}
      </div>
      {model.points.length <= 1 ? (
        <div className="relative">
          <div className="max-md:hidden">
            <GhostTrend width={820} height={150} points="40,110 200,92 360,96 520,70 680,64 780,52" dot={[40, 110]} />
          </div>
          <div className="md:hidden">
            <GhostTrend width={358} height={130} points="30,96 90,80 150,84 210,62 270,56 328,44" dot={[30, 96]} />
          </div>
          <div className="absolute inset-0 grid place-items-center px-3">
            <p className="max-w-full rounded-xl bg-surface-container-lowest px-3.5 py-2 text-center text-md font-bold text-balance text-primary shadow-[0_0_0_1px_var(--color-outline-variant)]">
              One more paper draws {sparseName ?? "the"} trend.
            </p>
          </div>
        </div>
      ) : (
        <TrendChart model={model} monthLabel={monthLabel} dateLabel={dateLabel} />
      )}
    </section>
  )
}
