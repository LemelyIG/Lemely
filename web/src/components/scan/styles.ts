/** Shared class recipes for the scan flow (plan Token map; mock `.btn`, `.ib`, `.d30`). */
export const btn = "inline-flex min-h-11 items-center justify-center gap-2 rounded-button px-[18px] py-[11px] text-sm font-bold transition-[transform,background-color] duration-150 ease-out motion-safe:active:scale-[.97] disabled:pointer-events-none disabled:opacity-50"
export const btnPrimary = `${btn} bg-primary text-on-primary hover:bg-primary-hover`
export const btnTonal = `${btn} bg-primary-container text-primary`
/** The third choice on a screen that already has a filled and a tonal button: text only. */
export const btnQuiet = `${btn} bg-transparent text-primary`
/** A text link set as a button: a 44px target that reads as a link (Undo, Review order). */
export const btnLink = "min-h-11 flex-none cursor-pointer rounded-button px-1.5 text-sm font-bold text-primary disabled:pointer-events-none disabled:opacity-50"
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
 * covers both). A page taller than that (a 40-question board) scrolls clear of the bar on its own:
 * the shell's `<main>` pads for the bar (`max-sidebar:pb-bottom-nav`), so the page needs no clearance of
 * its own.
 *
 * The minimum fills the viewport exactly below 721px, so a short page's buttons sit at the bottom without
 * a scroll. On the web `<main>` pads the bar, the home-indicator inset and 36px (84px = the 48px of chrome
 * above it and those 36px). From 721px to 819px the top bar is the taller floating one (about 92px), so a
 * short page there scrolls by the difference; a shell banner does the same. The native frame's `<main>`
 * pads its own bar (`--native-tabbar-h`, not the web token), so its arm is a fixed 128px, the same total it
 * always had (the 72px of chrome above plus an allowance for the bar), and it does not move with the web token.
 */
export const PHONE_PAGE_HEIGHT =
  "min-h-dvh max-sidebar:min-h-[calc(100dvh-var(--bottom-nav-height)-env(safe-area-inset-bottom)-84px)] native:min-h-[calc(100dvh-128px-env(safe-area-inset-bottom))]"
/** The same, centred in a column on a tablet or desktop (no minimum there). */
export const PAGE_HEIGHT = `${PHONE_PAGE_HEIGHT} tablet:min-h-0`
/** The single column of a check, pre-marking or share screen on a tablet or desktop: 560px, on the page itself rather than a pale panel. */
export const PAGE_COLUMN = "bg-surface tablet:mx-auto tablet:w-140 tablet:bg-transparent tablet:py-9"
/** The check screen on a desktop: the paper and its buttons beside the pages, so it needs more than the single 560px column. */
export const PAGE_COLUMN_WIDE = "bg-surface tablet:mx-auto tablet:w-full tablet:max-w-264 tablet:bg-transparent tablet:py-9"
