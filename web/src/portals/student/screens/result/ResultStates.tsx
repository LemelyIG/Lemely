/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V3 */
import { Button } from "@/components/ui/button"
import { EmptyState } from "@/components/ui/state-views"
import { ApiError } from "@/lib/api"
import { studentLoadFailureMessage } from "@/lib/studentOutcome"

const PARENT_NOT_THEIRS = "This result isn’t linked to your account."

/* Mock #skel: hero 250/32, card 210/24, heading 28 x 60%, two rows 76/20. Desktop adds the right
   column, where the rows will sit. Sizes and radii live in result.css. */
export function ResultSkeleton({ parent = false }: { parent?: boolean } = {}) {
  return (
    <div
      role="status"
      aria-label={parent ? "Loading the result" : "Loading your result"}
      aria-busy="true"
      className="grid gap-3.5 shell-lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] shell-lg:gap-8"
    >
      <div className="grid content-start gap-3.5">
        <div className="s1-skel s1-skel-hero" />
        <div className="s1-skel s1-skel-card" />
      </div>
      <div className="grid content-start gap-3.5">
        <div className="s1-skel s1-skel-head" />
        <div className="s1-skel s1-skel-row" />
        <div className="s1-skel s1-skel-row" />
      </div>
    </div>
  )
}

/* Names the problem (the shared student wording, never a raw error) and offers both the retry and the way out. */
export function ResultError({ error, onRetry, onBack, parent = false }: { error: unknown; onRetry: () => void; onBack: () => void; parent?: boolean }) {
  // A refusal (403) will not pass on a retry: offer only the way out.
  const refused = error instanceof ApiError && error.status === 403
  return (
    <div role="alert" className="s1-err">
      <h2 className="text-on-surface">{parent ? "Couldn’t load the result." : "Couldn’t load your result."}</h2>
      <p className="text-body-md text-on-surface-variant">{parent && refused ? PARENT_NOT_THEIRS : studentLoadFailureMessage(error)}</p>
      <div className="flex flex-wrap gap-2">
        {refused ? null : (
          <Button variant="primary" onClick={onRetry}>
            Try again
          </Button>
        )}
        <Button variant="ghost" onClick={onBack}>
          {parent ? "Back to progress" : "Back to overview"}
        </Button>
      </div>
    </div>
  )
}

/* K7. `kicker={null}`: the kit's default "Empty" label above the heading is the eyebrow the redesign rejected. */
export function ResultNotFound({ onCorrect, onBack }: { onCorrect: () => void; onBack: () => void }) {
  return (
    <EmptyState
      kicker={null}
      heading="No paper recorded at this address"
      body="We don't have a result stored under this link. It may have been removed, or the address may be wrong."
      marginalia="Nothing filed here"
      action={{ label: "Correct a paper", onClick: onCorrect }}
      secondaryAction={{ label: "Back to overview", onClick: onBack }}
    />
  )
}
