import { Check } from "@phosphor-icons/react"
import type { SheetModel } from "../model/topicsModel"
import { SubjectDot } from "../shared/SubjectDot"

/** The sheet body (WS) and the desktop side panel (TDK) share this. */
export function TopicDetail({ model, tone, titleAs: Title = "h2" }: { model: SheetModel; tone?: string; titleAs?: "h2" | "span" }) {
  return (
    <div className="flex flex-col gap-3.5">
      <div className="grid gap-0.5">
        <Title className="m-0 font-display text-[24px] leading-[1.15] font-extrabold tracking-[-0.02em] text-primary">
          {model.title}
        </Title>
        <span className="inline-flex items-center gap-1.5 text-[13px] font-medium text-on-surface-variant">
          {tone ? <SubjectDot tone={tone} /> : null}
          {model.sub}
        </span>
      </div>
      <ul className="m-0 grid list-none gap-2 p-0" aria-label="Marks lost per paper">
        {model.losses.map((loss) => (
          <li key={loss.key} className="grid grid-cols-[120px_minmax(0,1fr)_36px] items-center gap-2.5 text-[13px] font-medium text-on-surface-variant">
            <span>{loss.label}</span>
            <i aria-hidden="true" className="h-2 rounded bg-[color-mix(in_oklch,var(--color-on-error-container),white_55%)]" style={{ width: `${loss.width}%` }} />
            <b className="text-right font-mono text-[14px] font-bold text-on-error-container">−{loss.lost}</b>
          </li>
        ))}
      </ul>
      <h3 className="m-0 text-[18px] font-extrabold tracking-[-0.01em] text-on-surface">{model.doingHeading}</h3>
      <ul className="m-0 grid list-none gap-2 p-0 text-[14px] leading-[1.4] font-medium text-on-surface">
        {model.doing.length === 0 ? <li className="text-on-surface-variant">{model.nothingDoing}</li> : null}
        {model.doing.map((line) => (
          <li key={line.kind} className="flex items-center gap-2">
            {line.kind === "assigned" ? (
              <em className="rounded-md bg-primary-container px-1.5 py-[3px] text-[12px] leading-none font-bold whitespace-nowrap text-primary not-italic">
                Assigned
              </em>
            ) : (
              <Check size={16} weight="bold" aria-hidden="true" className="flex-none text-success-text" />
            )}
            {line.text}
          </li>
        ))}
      </ul>
    </div>
  )
}
