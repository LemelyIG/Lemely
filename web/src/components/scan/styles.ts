/** Shared class recipes for the scan flow (plan Token map; mock `.btn`, `.ib`, `.d30`). */
export const btn = "inline-flex min-h-11 items-center justify-center gap-2 rounded-button px-[18px] py-[11px] text-sm font-bold transition-[transform,background-color] duration-150 ease-out motion-safe:active:scale-[.97] disabled:pointer-events-none disabled:opacity-50"
export const btnPrimary = `${btn} bg-primary text-on-primary hover:bg-primary-hover`
export const btnTonal = `${btn} bg-primary-container text-primary`
export const btnOutline = `${btn} bg-surface-container-lowest text-on-surface ring-[1.5px] ring-inset ring-outline`
export const btnTide = `${btn} min-h-[52px] bg-inverse-primary text-(--md-stage-on-tide) text-md`
export const linkTide = "min-h-11 cursor-pointer border-0 bg-transparent text-md font-bold text-inverse-primary"
export const iconDark = "grid size-11 place-items-center rounded-button bg-inverse-surface/60 text-white"
export const iconLight = "grid size-11 place-items-center rounded-button bg-primary-container text-primary"
export const display30 = "font-display text-3xl font-extrabold leading-[1.12] tracking-[-.03em] text-balance"

export const STACK_IN_KEYFRAMES = "@keyframes stack-in{from{transform:translateY(-40px)}to{transform:none}}@keyframes quad-flash{0%,100%{fill-opacity:.1}40%{fill-opacity:.38}}"

/** Safe-area padding for the full-bleed camera overlay (viewport-fit=cover). */
export const SAFE_TOP_BAR = "pt-[max(14px,env(safe-area-inset-top))] pb-3.5"
export const SAFE_BOTTOM_BAR = "pb-[calc(30px+env(safe-area-inset-bottom))]"
export const SAFE_CLOSE_TOP = "top-[max(14px,env(safe-area-inset-top))]"

/*
 * Height of a full-page scan screen on a phone: the viewport less the fixed tab bar, and less the
 * shell's own top bar and `<main>` padding (44px + 4px on the web, up to 64px on Android; 72px
 * covers both). The shell's clearance for the tab bar (`max-sidebar:pb-bottom-nav`, a variant on a
 * plain-CSS class) never applies (`<main>` keeps its 36px), so a full-viewport page ran its
 * buttons under the bar.
 *
 * A page taller than that minimum (a 40-question board) still ended 7px under the bar: the bar is 63px,
 * not the token's 56px, and `<main>` clears only 36px of it. So below the sidebar width the page keeps
 * 40px of its own beneath it (plus the home-indicator inset), which leaves 76px of clearance for the 63px
 * bar. It is a margin, not padding, so a short page's own bottom edge does not move; the page and margin
 * together never exceed the viewport, so a short page still does not scroll. The native frame's `<main>`
 * clears its own bar, so it takes no extra.
 *
 * The shell is the real fault, but Home, Me, Flashcards and Study plan pad themselves for it (`pb-24`,
 * `max-sidebar:pb-12`), so fixing `<main>` would double their gap. Fix them together or not at all.
 */
export const PHONE_PAGE_HEIGHT =
  "min-h-dvh max-sidebar:mb-[calc(40px+env(safe-area-inset-bottom))] native:mb-0 max-sidebar:min-h-[calc(100dvh-var(--bottom-nav-height)-env(safe-area-inset-bottom)-72px)]"
/** The same, centred in a column on a tablet or desktop (no minimum there). */
export const PAGE_HEIGHT = `${PHONE_PAGE_HEIGHT} tablet:min-h-0`
