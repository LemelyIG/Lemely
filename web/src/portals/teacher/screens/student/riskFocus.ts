/**
 * Keyboard focus across an at-risk flag that changes shape under it.
 *
 * Acknowledging a flag swaps its Acknowledge button for an "Acknowledged" tag, so the button the teacher just
 * pressed unmounts and the browser drops focus to `<body>`. The click `request`s the tag; the tag's ref
 * callback `claim`s it as it mounts. No DOM query and no timer: a ref only fires once its element exists,
 * which is exactly when focus can move.
 *
 * A request is spent on its first matching claim (a re-render re-attaches refs, which must not refocus), and
 * dropped if focus is already on something other than `<body>`: the teacher has moved on, so a late refetch
 * must not pull them back. A failed acknowledge `cancel`s it, so a later refresh that shows the same flag
 * acknowledged by someone else does not take focus either.
 */
export interface AckFocus {
  request(reason: string): void
  cancel(): void
  claim(reason: string): (el: HTMLElement | null) => void
}

export function createAckFocus(): AckFocus {
  let pending: string | null = null
  return {
    request(reason) {
      pending = reason
    },
    cancel() {
      pending = null
    },
    claim(reason) {
      return (el) => {
        if (!el || pending !== reason) return
        pending = null
        const doc = el.ownerDocument
        if (doc.activeElement && doc.activeElement !== doc.body) return
        el.focus()
      }
    },
  }
}
