/* Hallmark · pre-emit critique: P4 H4 E4 S5 R5 V4 */
import { activeEnv, type AdminEnv } from "@/lib/adminEnv"
import { cn } from "@/lib/utils"

/**
 * Names the backend the admin console is writing to, and renders nothing on
 * any other host. In the kit because a dialog's scrim covers the console's own
 * environment bar, so the dialog has to say it. Styled by `admin-env.css`.
 * `env` names a backend a caller already bound (a dialog whose request goes
 * there); left out, it is the console's current one.
 */
export function EnvPill({ id, className, env = activeEnv() }: { id?: string; className?: string; env?: AdminEnv | null }) {
  if (env === null) return null
  return (
    <span id={id} data-env={env} className={cn("lm-admin-pill shrink-0 rounded-pill px-2.5 py-1 text-eyebrow", className)}>
      {env === "production" ? "Production" : "Staging"}
    </span>
  )
}
