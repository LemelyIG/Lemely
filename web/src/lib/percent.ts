/**
 * Percent of raw marks, built to give the same whole number as the server (`lemely.core.rounding`): to 2 dp
 * first, the precision a stored attempt percentage has, then half up. 23/40 is 58 on every screen, never 57.
 * Only the whole number is promised to match: at an exact 2 dp tie Python rounds to even and JS up
 * (1/32 is 3.12 against 3.13).
 */
export function exactPercent(awarded: number, maximum: number): number {
  return maximum > 0 ? Math.round((awarded / maximum) * 10000) / 100 : 0
}

export function percentOf(awarded: number, maximum: number): number {
  return Math.round(exactPercent(awarded, maximum))
}
