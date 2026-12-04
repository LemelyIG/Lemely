/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { ReactNode } from "react"
import { Button, type ButtonProps } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { stopRepeat, useArm } from "./useArm"

interface ArmButtonProps extends Omit<ButtonProps, "onClick" | "children"> {
  label: ReactNode
  /** What the second press says it will do: "Click again to …". */
  armedLabel: string
  /** What the press would act on; a change disarms it. */
  armKey?: string
  onConfirm: () => void
}

/** A button that acts on its second press. Nobody types anything to confirm. */
export function ArmButton({ label, armedLabel, armKey = "", onConfirm, className, onBlur, onKeyDown, ...props }: ArmButtonProps) {
  const { armed, press, reset } = useArm(armKey)
  return (
    <>
      <Button
        {...props}
        data-armed={armed || undefined}
        className={cn("lm-ref-arm", className)}
        onClick={() => press(onConfirm)}
        onKeyDown={(event) => {
          stopRepeat(event)
          onKeyDown?.(event)
        }}
        onBlur={(event) => {
          reset()
          onBlur?.(event)
        }}
      >
        {armed ? armedLabel : label}
      </Button>
      <span role="status" className="sr-only">
        {armed ? armedLabel : ""}
      </span>
    </>
  )
}
