/* Hallmark · pre-emit critique: P3 H4 E4 S4 R4 V3 */
import { HairRows, RankRow } from "@/components/redesign"
import { rankRowProps } from "../model/subjectModel"
import type { RankRowModel } from "../model/topicCopy"
import { SubjectDot } from "../shared/SubjectDot"

export function TopicList({
  rows,
  selectedKey,
  tones,
  onSelect,
}: {
  rows: RankRowModel[]
  /** Subject code to dot colour, from the unfiltered list so colours stay put. */
  tones: Record<string, string>
  selectedKey: string | null
  onSelect: (row: RankRowModel) => void
}) {
  return (
    <HairRows ordered aria-label="Topics to work on">
      {rows.map((row) => (
        <RankRow
          key={row.key}
          {...rankRowProps(row)}
          sub={
            <span className="inline-flex items-center gap-1.5">
              {tones[row.subjectCode] ? <SubjectDot tone={tones[row.subjectCode]} /> : null}
              {row.sub}
            </span>
          }
          selected={row.key === selectedKey} onClick={() => onSelect(row)} />
      ))}
    </HairRows>
  )
}
