/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V3 */
import { useState } from "react"
import { H2Row, HairRow, HairRows } from "@/components/redesign"
import type { SubjectDetail } from "@/lib/parentTypes"
import { paperRows } from "../model/subjectModel"
import { gradeTextClass } from "./gradeTone"

/** Each row with an attempt opens that paper's read-only result; `HairRow` draws the chevron for a row that goes somewhere. */
export function PapersDone({ detail }: { detail: SubjectDetail }) {
  const [expanded, setExpanded] = useState(false)
  const { rows, moreLabel } = paperRows(detail, expanded)
  return (
    <section className="grid" aria-label="Papers they’ve done">
      <H2Row title="Papers they’ve done" link={moreLabel ? { label: moreLabel, onClick: () => setExpanded(true) } : undefined} />
      <HairRows aria-label="Papers they’ve done">
        {rows.map((row) => (
          <HairRow
            key={row.key}
            leading={<b className={`block w-9 text-center font-display text-3xl leading-none font-extrabold ${gradeTextClass(row.grade)}`}>{row.grade}</b>}
            title={row.title}
            sub={<span className="font-mono">{row.sub}</span>}
            to={row.href}
          />
        ))}
      </HairRows>
    </section>
  )
}
