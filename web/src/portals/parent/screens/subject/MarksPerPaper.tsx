/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useState } from "react"
import { H2Row, StepsPath, type StepsPaper } from "@/components/redesign"
import type { SubjectDetail } from "@/lib/parentTypes"
import { seriesTabs, sparseBasis, stepsModel, trendLine } from "../model/subjectModel"
import { gradeTextClass } from "./gradeTone"
import { PaperToggle } from "./PaperToggle"

export function MarksPerPaper({ detail, subjectName }: { detail: SubjectDetail; subjectName: string }) {
  const tabs = seriesTabs(detail)
  const [paper, setPaper] = useState(tabs[0]?.paperNumber ?? 0)
  const series = detail.series.find((s) => s.paperNumber === paper) ?? detail.series[0]
  if (!series) return null
  const steps = stepsModel(series, detail.goalGrade)
  // The mock puts "7 to go" inside the goal block and leaves only "68/80 · A* line" beneath it.
  const goalCaption = steps.goalNote ? steps.goalCaption?.replace(` · ${steps.goalNote}`, "") : steps.goalCaption
  const trend = trendLine(series)
  const sparse = detail.papers.length === 1

  return (
    <section className="grid gap-2.5" aria-label="Marks per paper">
      <H2Row
        title="Marks per paper"
        right={tabs.length > 1 ? <PaperToggle tabs={tabs} value={series.paperNumber} onChange={setPaper} /> : undefined}
      />
      <StepsPath
        key={series.paperNumber}
        papers={steps.papers as StepsPaper[]}
        goal={steps.goal as StepsPaper["grade"]}
        goalPct={steps.goalPct}
        goalCaption={goalCaption}
        goalNote={steps.goalNote}
        aria-label={steps.ariaLabel}
      />
      {sparse ? (
        <p className="m-0 mt-1 text-dense-lg leading-[1.4] font-medium text-on-surface-variant">{sparseBasis(subjectName)}</p>
      ) : trend ? (
        <p className="m-0 text-sm font-medium text-on-surface-variant">
          Heading for {trend.article} <b className={gradeTextClass(trend.grade)}>{trend.grade}</b>
          {trend.change ? ` · ${trend.change}` : null}
        </p>
      ) : null}
    </section>
  )
}
