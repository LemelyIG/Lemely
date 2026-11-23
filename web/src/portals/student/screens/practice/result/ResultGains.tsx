/* Hallmark · pre-emit critique: P4 H3 E4 S4 R4 V3 */
// web/src/portals/student/screens/practice/result/ResultGains.tsx  (.gain3)
import { CountUp } from "@/components/ui/celebration"
import { GoldRing } from "@/components/redesign"

export function ResultGains({
  gains, justSubmitted,
}: {
  gains: { marks: { value: number; label: string }; xp: number | null; today: [number, number, number]; todayLabel: string }
  justSubmitted: boolean
}) {
  const cells = gains.xp === null ? "grid-cols-2" : "grid-cols-3"
  return (
    <div className={`grid ${cells} text-center`}>
      <span className="grid justify-items-center gap-0.5">
        <b className={`font-mono text-[24px] font-extrabold ${gains.marks.value > 0 ? "text-success-text" : "text-on-surface"}`}>
          {gains.marks.value > 0 ? "+" : ""}
          {justSubmitted ? <CountUp value={gains.marks.value} from={0} /> : gains.marks.value}
        </b>
        <small className="font-sans text-[12.5px] font-medium text-on-surface-variant">{gains.marks.label}</small>
      </span>
      {gains.xp !== null ? (
        <span className="grid justify-items-center gap-0.5">
          <b className="font-mono text-[24px] font-extrabold text-primary">+{gains.xp}</b>
          <small className="font-sans text-[12.5px] font-medium text-on-surface-variant">XP</small>
        </span>
      ) : null}
      <span className="grid justify-items-center gap-0.5">
        <GoldRing parts={gains.today} size={32} label={gains.todayLabel} />
        <small className="font-sans text-[12.5px] font-medium text-on-surface-variant">{gains.todayLabel}</small>
      </span>
    </div>
  )
}
