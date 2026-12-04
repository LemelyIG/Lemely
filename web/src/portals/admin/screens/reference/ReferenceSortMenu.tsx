/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { ArrowsDownUp } from "@phosphor-icons/react"
import type { DatasetId } from "@/lib/adminReference"
import { ReferenceMenu } from "./ReferenceMenu"
import { SORT_FIELDS, type ReferenceState } from "./referenceModel"

type Sort = Pick<ReferenceState, "sort" | "dir">

export function ReferenceSortMenu({ dataset, sort, dir, onChange }: Sort & { dataset: DatasetId; onChange: (sort: Sort) => void }) {
  const fields = SORT_FIELDS[dataset]
  const current = fields.find(({ field }) => field === sort)
  return (
    <ReferenceMenu
      label="Sort"
      iconOnly
      value={current ? `${current.label}, ${dir === "asc" ? "ascending" : "descending"}` : undefined}
      icon={<ArrowsDownUp size={16} aria-hidden className="flex-none" />}
      active={current !== undefined}
      groupLabels={["Sort by", "Direction"]}
      groups={[
        [
          { id: "default", label: "Default order", checked: current === undefined, onSelect: () => onChange({ sort: null, dir: "asc" }) },
          ...fields.map(({ field, label }) => ({ id: field, label, checked: field === sort, onSelect: () => onChange({ sort: field, dir }) })),
        ],
        current
          ? [
              { id: "asc", label: "Ascending", checked: dir === "asc", onSelect: () => onChange({ sort, dir: "asc" }) },
              { id: "desc", label: "Descending", checked: dir === "desc", onSelect: () => onChange({ sort, dir: "desc" }) },
            ]
          : [],
      ]}
    />
  )
}
