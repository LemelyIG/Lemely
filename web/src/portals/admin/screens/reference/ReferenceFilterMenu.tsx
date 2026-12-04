/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { ReferenceMenu } from "./ReferenceMenu"

interface FilterOption {
  value: string
  label: string
  detail?: string
}

/** One filter. The server takes one value for each, so this is a single choice. */
export function ReferenceFilterMenu<T extends string>({
  label,
  any,
  value,
  options,
  onChange,
}: {
  label: string
  any: string
  value: T | null
  options: readonly FilterOption[]
  onChange: (value: T | null) => void
}) {
  // A value from the address bar may not be among the options; it still filters.
  const known = options.some((option) => option.value === value)
  const all = value === null || known ? options : [{ value, label: value }, ...options]
  return (
    <ReferenceMenu
      label={label}
      value={value === null ? undefined : (all.find((option) => option.value === value)?.label ?? value)}
      active={value !== null}
      disabled={all.length === 0}
      groups={[
        [{ id: "any", label: any, checked: value === null, onSelect: () => onChange(null) }],
        all.map((option) => ({
          id: option.value,
          label: option.label,
          detail: option.detail,
          checked: option.value === value,
          onSelect: () => onChange(option.value as T),
        })),
      ]}
    />
  )
}
