/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useState } from "react"
import { ShieldCheck } from "@phosphor-icons/react"
import type { AdminEnv } from "@/lib/adminEnv"
import { dropElevation, elevationLeft } from "@/lib/elevation"
import { useToast } from "@/components/ui/toast"
import "./confirm.css"

/* "Elevated · 9:41" while production is elevated; pressing it ends the elevation. */

const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`

export function ElevatedChip({ env = "production" }: { env?: AdminEnv }) {
  const [left, setLeft] = useState(() => elevationLeft(env))
  const { toast } = useToast()

  useEffect(() => {
    setLeft(elevationLeft(env))
    const timer = setInterval(() => setLeft(elevationLeft(env)), 1000)
    return () => clearInterval(timer)
  }, [env])

  if (left <= 0) return null
  return (
    <button
      type="button"
      className="lm-elev"
      aria-label={`Elevated for ${clock(left)}. End the elevated session`}
      onClick={() => {
        dropElevation(env)
        setLeft(0)
        toast({ title: "Elevated session ended" })
      }}
    >
      <ShieldCheck size={16} aria-hidden="true" />
      <span aria-hidden="true">Elevated · {clock(left)}</span>
    </button>
  )
}
