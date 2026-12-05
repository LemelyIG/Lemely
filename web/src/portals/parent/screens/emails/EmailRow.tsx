/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { useId, type ReactNode } from "react"
import { Switch } from "@/components/ui/switch"

/** The mock's `.emr`: icon tile, label and sub, switch. One switch saves as it is pressed. */
export function EmailRow({
  icon,
  label,
  switchLabel,
  sub,
  checked,
  onChange,
  error,
  busy,
}: {
  icon: ReactNode
  label: ReactNode
  /** The switch's accessible name, kept out of sight because the row text already shows it. */
  switchLabel: string
  sub: string
  checked: boolean
  onChange: (next: boolean) => void
  error: string | null
  busy: boolean
}) {
  const switchId = useId()
  return (
    <li className="grid min-h-16 grid-cols-[40px_minmax(0,1fr)_auto] items-center gap-3 py-3 shadow-[0_-1px_0_var(--color-outline-variant)]">
      <span aria-hidden="true" className="grid size-10 place-items-center rounded-chip bg-primary-container text-primary">
        {icon}
      </span>
      <label htmlFor={switchId} className="grid min-w-0 cursor-pointer select-none self-stretch content-center">
        <b className="text-md font-bold text-on-surface">{label}</b>
        <span className="text-dense font-medium text-on-surface-variant">{sub}</span>
        {error ? (
          <span role="alert" className="text-dense font-medium text-error">
            {error}
          </span>
        ) : null}
      </label>
      <Switch
        id={switchId}
        aria-label={switchLabel}
        label={switchLabel}
        wrapperClassName="[&_label]:sr-only"
        className="before:absolute before:-inset-x-1 before:-inset-y-2 before:content-['']"
        checked={checked}
        onCheckedChange={onChange}
        state={busy ? "loading" : undefined}
      />
    </li>
  )
}
