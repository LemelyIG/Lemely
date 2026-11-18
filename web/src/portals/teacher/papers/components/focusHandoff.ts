/** Which control takes focus once the row has swapped state: Reshare after an unshare, the row's open button after a reshare. */
export type HandoffTarget = "reshare" | "open"

export interface FocusHandoff {
  /** Remember that this row's `target` control should take focus when it mounts. */
  request(attemptId: string, target: HandoffTarget): void
  /** Drop a pending request. */
  cancel(): void
  /** A ref callback for the control that would receive focus. Safe to create on every render. */
  claim(attemptId: string, target: HandoffTarget): (el: HTMLElement | null) => void
}

/**
 * Keyboard focus across a row that changes shape under it.
 *
 * Unshare and Reshare swap which controls a row renders, so the button the user just pressed unmounts and
 * the browser drops focus to `<body>`. The mutation's success handler `request`s the replacement; the
 * replacement's ref callback `claim`s it as it mounts. No DOM query and no timer: a ref only fires once its
 * element exists, which is exactly when focus can move.
 *
 * A request is spent on its first matching claim (a re-render re-attaches refs, which must not refocus),
 * and dropped if focus is already on something other than `<body>`: the user has moved on, so a late
 * refetch must not pull them back.
 */
export function createFocusHandoff(): FocusHandoff {
  let pending: { attemptId: string; target: HandoffTarget } | null = null
  return {
    request(attemptId, target) {
      pending = { attemptId, target }
    },
    cancel() {
      pending = null
    },
    claim(attemptId, target) {
      return (el) => {
        if (!el || !pending || pending.attemptId !== attemptId || pending.target !== target) return
        pending = null
        const doc = el.ownerDocument
        if (doc.activeElement && doc.activeElement !== doc.body) return
        el.focus()
      }
    },
  }
}
