/**
 * Handing keyboard focus back to what opened the answers.
 *
 * Opening one question's answers swaps the pane the opener lived in (the summary's See answers or question
 * rows, a heatmap column header), and closing the panel beside the heatmap unmounts the control that was
 * focused. In both cases the browser drops focus to `<body>`, so a keyboard user would start again from the top
 * of the page. The opener marks itself with `data-opener`, the screen remembers which one was used, and once
 * the answers close this finds it again. It runs from an effect after the commit, so the opener exists; no timer.
 *
 * Several controls can carry the same key (the summary draws See answers as cards, rows and phone bars, and
 * CSS hides all but one), so the first one that is actually on screen takes focus; focusing a hidden one
 * would do nothing.
 */
export function focusDecision(wasOpen: boolean, isOpen: boolean, focusAvailable: boolean): "heading" | "opener" | "none" {
  if (!focusAvailable || wasOpen === isOpen) return "none"
  return isOpen ? "heading" : "opener"
}

export type Opener =
  | { kind: "question"; questionId: string }
  | { kind: "cell"; attemptId: string; questionId: string }
  | { kind: "answer"; attemptId: string }

export function openerKey(opener: Opener): string {
  switch (opener.kind) {
    case "question":
      return `question:${opener.questionId}`
    case "cell":
      return `cell:${opener.attemptId}:${opener.questionId}`
    case "answer":
      return `answer:${opener.attemptId}`
  }
}

interface Focusable {
  getAttribute(name: string): string | null
  getClientRects(): ArrayLike<unknown>
  focus?: () => void
}

/** Focuses the visible control that opened the answers. Returns whether one took focus. */
export function restoreOpenerFocus(root: { querySelectorAll(selector: string): ArrayLike<Focusable> } | null, opener: Opener | null): boolean {
  if (!root || !opener) return false
  const key = openerKey(opener)
  for (const el of Array.from(root.querySelectorAll("[data-opener]"))) {
    if (el.getAttribute("data-opener") === key && el.getClientRects().length > 0 && el.focus) {
      el.focus()
      return true
    }
  }
  return false
}
