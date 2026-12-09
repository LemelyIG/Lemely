/*
 * What identifies "a different screen" for the entrance animation
 * `ScreenOutlet`/`ScreenFrame` play (`.lm-screen`'s `lm-in`, DESIGN.md §9).
 *
 * The obvious answer — `location.key`, one per history entry — is wrong,
 * because not every history entry is a new screen. `useDialogHistory` opens
 * an overlay by pushing an entry at the URL the reader is already on, and
 * `react-router`'s `navigate()` reduces the `Location` it is handed to a path
 * string inside `normalizeTo` before `createLocation` runs, so `createLocation`
 * has no key left to carry over and mints a fresh one. Same URL, new key.
 *
 * Keyed on that, the wrapper remounted its whole subtree the instant any
 * overlay tried to open — destroying the `useState` in the screen that had
 * just been set to "this dialog is open", so screen-local dialogs could not
 * appear at all. Keyed on the URL instead, a same-URL push is correctly not a
 * new screen, and a real navigation still is.
 *
 * Sibling of `scrollRestorationKey`, and for the same reason: an expression
 * this load-bearing belongs somewhere a Node unit test can reach it, not
 * inline in a component the test runner cannot render (D3.20).
 */
export function screenKey(location: { pathname: string; search: string }): string {
  // The review queue is one screen: moving between its rows, or filtering it, must not remount it. It owns
  // the undo hold for the last decision, and a remount flushes that decision at once and drops the toast.
  if (/^\/teacher\/review(\/[^/]+)?\/?$/.test(location.pathname)) return "/teacher/review"
  // Admin reference data keeps its tab, filters, search and view in the address. Changing one is not arriving
  // somewhere new: a remount would replay the entrance and drop focus from the control just used.
  if (/^\/platform\/reference\/?$/.test(location.pathname)) return "/platform/reference"
  // The scan flow holds the student's picked work in state and drops ?source=file (a replace) once it has some:
  // that is the same screen, not a new one, or the picked pages would be thrown away by the remount.
  if (/^\/student\/correct\/?$/.test(location.pathname)) return "/student/correct"
  return location.pathname + location.search
}
