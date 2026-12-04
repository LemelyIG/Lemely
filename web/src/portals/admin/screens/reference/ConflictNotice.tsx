/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Button } from "@/components/ui/button"
import { conflictLines, type EditSession } from "./draftModel"

const PROTECTED: Record<string, string> = {
  teacher: "This row was added by a teacher, so it can't be changed from the console.",
  no_unique_key: "This row is missing the zone or year that identifies it, so it can't be changed.",
}

function YourValues({ session }: { session: EditSession }) {
  const typed = session.fields.filter(({ name }) => session.values[name] !== "")
  return (
    <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
      {typed.map(({ name, label }) => (
        <div key={name} className="contents">
          <dt>{label}</dt>
          <dd className="m-0 break-words font-mono tabular-nums">{session.values[name]}</dd>
        </div>
      ))}
    </dl>
  )
}

/**
 * Why a save was refused. When the row moved, what was typed stays beside the
 * row as it is now, and the only way on is to start again from that row:
 * nothing here overwrites someone else's change.
 */
export function ConflictNotice({ session, onRestart }: { session: EditSession; onRestart: () => void }) {
  const { conflict } = session
  if (conflict === null) return null
  const frame = "flex flex-col gap-3 rounded-inner bg-error-container p-3.5 text-body-sm text-on-error-container"
  switch (conflict.code) {
    case "row_changed": {
      const { current } = conflict
      if (current === null || current.row === null) {
        return (
          <div role="alert" className={frame}>
            <p className="m-0 font-semibold">This row was removed from staging while you were editing, so your changes weren't saved.</p>
            <p className="m-0">What you typed, to keep elsewhere if you need it:</p>
            <YourValues session={session} />
          </div>
        )
      }
      const lines = conflictLines(session, current)
      return (
        <div role="alert" className={frame}>
          <p className="m-0 font-semibold">This row changed in staging while you were editing, so your changes weren't saved.</p>
          {lines.length > 0 ? (
            <table className="w-full border-collapse text-start">
              <thead>
                <tr className="text-eyebrow">
                  <th scope="col" className="py-1 pe-3 text-start font-semibold">Field</th>
                  <th scope="col" className="py-1 pe-3 text-start font-semibold">Yours</th>
                  <th scope="col" className="py-1 text-start font-semibold">Now in staging</th>
                </tr>
              </thead>
              <tbody>
                {lines.map((line) => (
                  <tr key={line.name} className="border-t border-current/20">
                    <th scope="row" className="py-1.5 pe-3 text-start font-normal">{line.label}</th>
                    <td className="break-all py-1.5 pe-3 font-mono tabular-nums">{line.yours || "Empty"}</td>
                    <td className="break-all py-1.5 font-mono tabular-nums">{line.current || "Empty"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          <p className="m-0">Start again from the row as it is now. What you typed stays listed under each field.</p>
          <Button size="sm" className="self-start" onClick={onRestart}>
            Start again from the current row
          </Button>
        </div>
      )
    }
    case "draft_changed":
    case "draft_exists":
      return (
        <div role="alert" className={frame}>
          <p className="m-0 font-semibold">This row's draft changed since you opened it, so your changes weren't saved.</p>
          <p className="m-0">Close the editor and open the row again to see the draft as it is now.</p>
        </div>
      )
    case "protected_row":
      return (
        <div role="alert" className={frame}>
          <p className="m-0 font-semibold">{PROTECTED[conflict.reason] ?? "This row can't be changed from the console."}</p>
        </div>
      )
    case "invalid": {
      const label = (field: string) => session.fields.find(({ name }) => name === field)?.label ?? field
      return (
        <div role="alert" className={frame}>
          <p className="m-0 font-semibold">Nothing was saved. Fix these first:</p>
          <ul className="m-0 flex list-disc flex-col gap-1 ps-5">
            {conflict.issues.map(({ field, message }) => (
              <li key={`${field} ${message}`}>{field ? `${label(field)}: ${message}` : message}</li>
            ))}
          </ul>
        </div>
      )
    }
    case "other":
      return (
        <div role="alert" className={frame}>
          <p className="m-0 font-semibold">{conflict.message}</p>
        </div>
      )
  }
}
