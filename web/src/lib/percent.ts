/**
 * Percent of raw marks, the way the server does it (`lemely.core.rounding`): to 2 dp first, which is the
 * precision a stored attempt percentage has, then half up. 23/40 is 57.5 on every screen, never 57.
 */
export function exactPercent(awarded: number, maximum: number): number {
  return maximum > 0 ? Math.round((awarded / maximum) * 10000) / 100 : 0
}

export function percentOf(awarded: number, maximum: number): number {
  return Math.round(exactPercent(awarded, maximum))
}
