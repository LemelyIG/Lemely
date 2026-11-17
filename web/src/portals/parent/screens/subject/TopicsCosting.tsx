import { useNavigate } from "react-router-dom"
import { H2Row, HairRows, RankRow } from "@/components/redesign"
import { parentTopicsPath } from "../model/parentPaths"
import { rankRowProps } from "../model/subjectModel"
import type { RankRowModel } from "../model/topicCopy"

export function TopicsCosting({
  rows,
  childId,
  subjectCode,
  emptyCopy,
}: {
  rows: RankRowModel[]
  childId: string
  subjectCode: string
  emptyCopy: string
}) {
  const navigate = useNavigate()
  const allTopics = parentTopicsPath(childId, subjectCode)
  return (
    <section className="grid" aria-label="Topics costing marks">
      <H2Row title="Topics costing marks" link={rows.length > 0 ? { label: "All topics", to: allTopics } : undefined} />
      {rows.length === 0 ? (
        <p className="m-0 py-3 text-[13.5px] leading-[1.4] font-medium text-on-surface-variant">{emptyCopy}</p>
      ) : (
        <HairRows aria-label="Topics costing marks">
          {rows.map((row) => (
            <RankRow
              key={row.key}
              {...rankRowProps(row)}
              onClick={() => navigate(`${allTopics}&topic=${encodeURIComponent(row.topic)}`)}
            />
          ))}
        </HairRows>
      )}
    </section>
  )
}
