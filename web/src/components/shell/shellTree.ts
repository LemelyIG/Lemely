/*
 * Open-state rules for the sidebar's expandable group (student subjects).
 * Accordion: at most one row is open at a time. The current route's row
 * starts open; opening a row closes the others; navigating into a row opens it
 * (and closes the rest); leaving the rows leaves the open one as it is.
 */

export function initialOpenIds(
  rowIds: readonly string[],
  currentId: string | null,
  fallbackId: string | null = null,
): Set<string> {
  if (currentId && rowIds.includes(currentId)) return new Set([currentId])
  if (fallbackId && rowIds.includes(fallbackId)) return new Set([fallbackId])
  return new Set()
}

/** The tinted row (design A `li[data-current]`): the route's row, else the
 * fallback (today's session subject), else none. */
export function currentRowId(
  rowIds: readonly string[],
  currentId: string | null,
  fallbackId: string | null = null,
): string | null {
  if (currentId && rowIds.includes(currentId)) return currentId
  if (fallbackId && rowIds.includes(fallbackId)) return fallbackId
  return null
}

export function toggleOpen(open: ReadonlySet<string>, id: string): Set<string> {
  return open.has(id) ? new Set() : new Set([id])
}

export function openOnNavigate(open: ReadonlySet<string>, currentId: string | null): Set<string> {
  return currentId ? new Set([currentId]) : new Set(open)
}
