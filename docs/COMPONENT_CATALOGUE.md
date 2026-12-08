# Component catalogue — Phase 2.5 cross-cutting library

Every component named in `docs/LEMELY_UI_SPEC.md` §4 (C-1..C-13), built on the
`web/src/index.css` token layer (D2.10 / P2.5.1). All live in
`web/src/components/ui/`. Later phases compose these; they do not invent new
primitives without adding them here (MISSION §4).

Verified together: `npx tsc --noEmit` clean, `npm run build` clean, `npm run
lint` (oxlint) clean — zero new warnings beyond the pre-existing
`only-export-components` pattern already present across the codebase.

## C-1 — Grade badge
`grade-badge.tsx` — `GradeBadge({ grade, size, basis, estimated })`
- `size`: `hero` / `medium` / `inline`.
- `basis`: `achieved` (solid fill, grade-band color) vs `predicted`
  (outlined on surface — provisional by construction).
- `estimated`: forces a dashed border + a permanent "Estimated" label
  regardless of `basis` — an achieved grade can still rest on an estimated
  boundary lookup. Satisfies the "never invent precision" product principle.
- Exports `gradeBand(grade)` (also used by `boundary-bar.tsx`).

## C-2 — Mark display
`mark-display.tsx` — `MarkDisplay({ awarded, available, size, showPercent })`
- `size`: `hero` (display type scale) / `inline` (mono figures).
- "58 / 80" format + optional percentage.

## C-3 — Boundary bar
`boundary-bar.tsx` — `BoundaryBar({ score, maxScore, boundaries, estimated })`
- Segmented track colored by grade band, tick labels, "You — X/Y" marker,
  distance-to-next-boundary readout.
- `estimated`: dashed-border "Estimated boundaries" treatment.
- Empty `boundaries`: honest "Boundary data isn't available for this paper
  yet" message — never fabricates a boundary.

## C-4 — Confidence indicator
`confidence-indicator.tsx` — `ConfidenceIndicator({ tier, className, voice })` (per-
question compact) and `ConfidenceIndicatorSummary({ confident, uncertain,
needsReview, voice })` (per-paper aggregate).
- Three tiers (`confident` / `uncertain` / `needs-review`), each with its own
  icon (`CheckCircle` / `WarningCircle` / `Flag`) plus the `confidence-*`
  color tokens — quiet/unfilled when confident, filled+bordered+labeled when
  not. Survives greyscale.
- Tap-to-expand plain-language explanation (a real disclosure, not
  hover-only, so it works on touch).
- `voice`: `student` (default, "your teacher") or `parent` ("their teacher"),
  for the parent's read-only paper screen; `QuestionRow` passes it through.
- The most novel component per the UI spec — this is the primary trust
  surface for the marking product.

## C-5 — Weakness chip
`weakness-chip.tsx` — `WeaknessChip({ topic, severity, meta, variant, onClick })`
- `severity`: `minor` / `moderate` / `significant`, rendered as a 1/2/3-bar
  signal glyph + `aria-label` (not color alone). Reuses `t3`/`warn`/`err` —
  no dedicated severity token exists yet.
- `variant`: `list` (full row) / `grid` (tile) / `inline` (compact pill).
- Renders as `<button>` when `onClick` is given (drills into evidence).

## C-6 — Question row
`question-row.tsx` — `QuestionRow({ number, awarded, available, state, confidence, topic, expanded, onToggle, children, voice })`
- Composes C-2 (inline `MarkDisplay`) and C-4 (compact `ConfidenceIndicator`).
- `state`: `correct` / `partial` / `wrong`, each with its own icon
  (`CheckCircle` / `CircleHalf` / `XCircle`) over the `mark-*` tokens — the
  canonical color-is-not-the-only-signal case per QUALITY-BAR.
- Boxed question-number cell (exam-margin motif); controlled or uncontrolled
  expand/collapse for question detail.

## C-7 — Paper identity line
`paper-identity.tsx` — `PaperIdentity({ code, session, paperLabel })`
- "0580/42 · May/June 2023 · Paper 4 Variant 2" in `text-metadata`
  (JetBrains Mono) — consistent naming everywhere a paper is referenced.

## C-8 — Trend sparkline
`trend-sparkline.tsx` — `TrendSparkline({ ... })`
- Pure SVG polyline, no charting library. Directional read (`up`/`down`/
  `flat`) always paired with an icon + text label, never shape/color alone.
- Empty-state message when there are no attempts yet.

## C-9 — XP / streak indicator
`xp-streak.tsx` — `XPStreak({ variant, streakDays, frozen, xpTotal, level, weeklyXp, days, sources })`
- `variant`: `compact` (nav) / `expanded` (profile, adds a 7-day dot
  calendar + XP-source breakdown).
- `frozen` swaps the flame icon for a snowflake (shape, not just color) and
  mutes tone.
- Numbers render in `font-mono`, deliberately never the serif display face
  used for marks — this component must never look like it's showing a
  grade. No grade/mark prop exists on it by design (leaderboards/XP
  principle).

## C-10 — Processing state
`processing-state.tsx` — `ProcessingState({ stages, footer })`
- Multi-stage pipeline (read pages → identify paper → fetch scheme → mark
  questions → analyse), each `ProcessingStage` independently `pending` /
  `active` / `done` / `error`.
- `error` requires a real, specific `errorMessage` — the component renders
  nothing generic if omitted; no fallback "something went wrong" text exists
  anywhere in it.
- Optional `progress: {current, total, unit}` on the marking stage for
  "Question 7 of 21".
- Discrete per-stage glyphs + connecting stem, not a single animated bar —
  the explicit "resist a fake progress bar" requirement from the UI spec.
  Only the truly-active stage animates (a spinner), governed by the global
  `prefers-reduced-motion` rule already in `index.css`.

## C-11 — Empty / error / offline state family
`state-views.tsx` — `StateView({ kind, icon, tone, heading, body, action, secondaryAction })` + named wrappers `EmptyState` / `ErrorState` / `OfflineState`.
- One shared layout (icon circle / heading / body / action) across all three
  conditions, per the spec's "design a family, not one-offs" instruction.
- `error` defaults to the `warn` (amber) tone rather than `err` (red), per
  PRODUCT.md's guidance to avoid red-heavy error states for exam-stressed
  students; `tone` can override to `err` where genuinely warranted.
- `kicker?: string | null` is the mono label above the heading ("Error",
  "Offline", "Empty"). Omit for the per-kind default; `null` drops it, for a
  page that takes no eyebrows. `QueryState`'s `error.kicker` forwards it to the
  error, offline and no-data branches.

## C-12 — Role switcher
`role-switcher.tsx` — `RoleSwitcher({ roles, currentRoleId, onSwitch })`
- Accessible menu (`aria-haspopup`, `aria-expanded`, `role="menu"`,
  `role="menuitemradio"` + `aria-checked`), closes on outside-click/Escape.
- **Open question, documented in-file and in D2.10**: the UI spec names C-12
  once with no placement/trigger detail and no screen shows it. Built as a
  self-contained trigger; the P2.5.3 retrofit (or a later phase, if no
  current screen needs it) decides where it's actually mounted.

## C-13 — Navigation shells
`nav-shells.tsx` — `BottomNav` (mobile tab bar, student) and `SidebarNav`
(desktop vertical list, teacher/admin), both driven by a shared
`NavShellItem[]` (`id, label, icon, href?, onClick?, active, badge?`) — no
hardcoded routes.
- Both set `aria-current="page"` on the active item and reuse the exact
  focus-visible ring treatment from `button.tsx`.
- `item.href` renders a plain `<a>` for now; the P2.5.3 retrofit swaps in
  `react-router`'s `NavLink` where SPA routing is needed.

### Native frame additions (audit batch A)
- NF polish (lane P1): `SheetContent` takes `nativeHeader` (a title inside the grabber's drag region, so it sits
  close to the grabber) and `nativeBodyClassName` (default `p-6`). `Popover` takes `sheetTitle` (a short visible
  one-line title that names the native sheet) and exits through `useOverlayPhase` like `Modal`. `ListRow` takes
  `current` (`aria-current="page"` with the iOS tint or Android pill marker). `CloseButton` (TopBarSheets) is exported
  for sheets that want the Create sheet's corner close. `.lm-btn` carries the Android 48dp floor for any control.
- `fab.tsx` — `Fab({ icon, label, extended })`: the Android native phone's M3 FAB (56px, primary container,
  bottom-end above the tab bar, safe-area aware). Renders on Android phones only; iOS puts the same action in
  the large-title row (`ShellTopBar` `largeTitleAction`), desktop keeps the bar button. First user: the teacher's Create.
  `ScrollFab` is the same button with the scroll state inside it (extend at the top and on scroll up, collapse on scroll
  down), so a shell that mounts it does not re-render on scroll. The label stays mounted and its width and fade animate
  over 200ms on the M3 emphasized curve (instant under reduced motion), so the name never leaves the accessibility tree.
- `card.tsx` — `TitledCard({ title })`: heading inside the card on desktop and `other`; on the native frame the
  heading steps out as a mono section label above the grouped surface. `CardBody` carries `lm-native-card-body`.
- `NavShellItem.popup` — a button item that opens a dialog (More): `aria-haspopup="dialog"` and `aria-expanded`.
- `shell/MoreSheet.tsx` — the More tab on native phones: a titled bottom sheet of the destinations the tab bar
  does not hold (`ListGroup`/`ListRow`); tablet and desktop keep the drawer.

## C-14 — Checkbox
`checkbox.tsx` — `Checkbox({ label, ...inputProps })` (P3.8 chunk b)
- Not named in the UI-spec §4 C-1..C-13 list — added because T-07's
  bulk-approve needs a real multi-select control and nothing else in the
  library provides one.
- Native `<input type="checkbox">` (free keyboard/AT semantics), visually
  restyled via `appearance-none` + a `has-checked:`/`has-focus-visible:`
  driven wrapper box — the real input stays in the accessibility tree rather
  than being hidden behind a decorative sibling.

## C-15 — Stepper
`stepper.tsx` — `Stepper({ steps, current, onSelect, completed, disabled })` (P3.8 chunk c)
- Not named in the UI-spec §4 C-1..C-13 list — added because T-09's six-step
  quiz builder needs a real step-navigation control and nothing else in the
  library provides one.
- Every step is a real `<button>`, always reachable — the builder never
  gates which step a teacher may jump to, even once a quiz is read-only
  ("read-only" disables each step's own form controls, not navigation
  itself — a teacher must still be able to browse what was configured).
  `completed` renders a check mark instead of a number for a step that
  already has a value (a hint only, never a gate). `disabled` swaps every
  button for a plain `<span>` — not used by the quiz builder itself, kept
  for a future flow that needs to disable navigation too.
- `aria-current="step"` on the active step; native buttons carry full
  keyboard/AT semantics for free.

## C-16 — Slider
`slider.tsx` — `Slider({ value, onValueChange, min, max, step, "aria-label" })` (P4.8 chunk A)
- Not named in the UI-spec §4 C-1..C-13 list — added because S-02's weekly-
  study-time and per-topic confidence questions need a real range input and
  nothing else in the library provides one.
- Native `<input type="range">` restyled via `accent-accent` (keyboard/AT
  semantics free); `py-9px` wrapper gives the thumb a >=44px touch target
  without inflating the visible 6px track past DESIGN.md's meter rhythm.
- Deliberately owns no "skipped" state — that is a screen-level decision
  (D4.5): the caller (`QuestionnaireStep.tsx`'s `SkippableSlider`) tracks
  whether the student has touched the control and renders its own "Not set"
  affordance before the first interaction, so an unmoved slider never reads
  as an answer the student gave.

## Tutoring marketplace components (C-17..C-24, T15)

Defined in `docs/tutoring/SPEC.md` §d. Pure layout and copy logic lives in
`web/src/lib/tutoring/` so the node-only unit runner can test it; the
components are thin. All are token-only and use logical properties. The shared
rules: every chart has a real table alternative, no meaning is carried by
colour alone, ordinal data stays ordered, an under-threshold figure says it is
hidden instead of drawing an empty chart, and `loading` is a skeleton of the
same shape. Error and offline states belong to the fetching screen (C-11, via
`QueryState`). The copy rule (`check:copy`) bans "improvement" and "verified"
in all of these files.

## C-17 — Ordinal distribution
`ordinal-distribution.tsx` — `OrdinalDistribution({ ladder, distribution, subjectName, loading })`
- Horizontal stacked bar over the ordered ladder from `Outcomes.ladder`
  (never declared in the frontend). Pure SVG in percentages. Segments take the
  grade-band colours of C-1 via `gradeBand`; each is labelled with grade and
  count, and a label moves below the bar (with a leader line, spread apart)
  when its segment is too narrow to hold it.
- Every rung is listed under the bar, a rung nobody reached as 0. Caption
  states `n` (and how many more have no grade). "Show as table" toggles a real
  `<table>` with a caption. The chart is `role="img"` with a full-sentence
  label that speaks every rung.
- `state: "insufficient"` renders the C-11 compact empty state with S-34's copy,
  `k` taken from the figure. So does a "sufficient" figure whose graded count
  (`nGraded`, else the buckets) is under `k`: a second guard, so a bad payload
  cannot show a small group. The hidden state shows `k` and never a count.
  Logic: `lib/tutoring/ordinalLayout.ts` (`distributionHidden`).

## C-18 — Grade change summary
`grade-change-summary.tsx` — `GradeChangeSummary({ change, headingAs, loading })`
- Three-part bar, "Lower grade · Same grade · Higher grade", with
  `ArrowDown` / `Equals` / `ArrowUp` and a count each, `n` caption and the same
  table toggle. Title fixed in code ("Change in grade while with this tutor"),
  not a prop.
- Neutral by design: a light-to-dark ink ramp, no grade-band, green or red
  colour, so a lower grade is not drawn as a mark against the tutor. Each list
  item pairs a swatch of its segment's fill with its icon, word and count, so
  the segments are not told apart by lightness alone.
- Insufficient state as C-17, including the second guard on `nPaired` under `k`.
  Logic: `lib/tutoring/gradeChange.ts` (`gradeChangeHidden`).

## C-19 — Slot picker
`slot-picker.tsx` — `SlotPicker({ slots, value, onChange, loading, disabled, disabledReason })`
- Day chips (wrapping) and the times of the chosen day, both native radio
  groups, so arrow keys move within each group. Slots are grouped by the
  tutor's calendar day in the tutor's zone, with the zone label in the legend;
  a day without times is still a chip ("No times") and shows "No times on this
  day." when chosen. A repeated hour when the clocks go back carries its UTC
  offset, so no label stands for two instants. The chosen day and the chosen
  time each show a check, and the time is repeated in words.
- `onChange` takes `Slot | null`: when a refetch no longer offers the chosen
  time, the picker calls `onChange(null)` (judged only on settled data, not
  while `loading`), so a request is never sent for a time that is gone. A time
  still offered is kept, and so is the day being looked at while it is in the
  window. Logic: `lib/tutoring/slotGroups.ts` (`isSelectionStale`,
  `resolveActiveDay`).

## C-20 — Booking status
`booking-status.tsx` — `BookingStatus({ state })`
- Icon and word for each of the eight effective states (SPEC §a.3), on the
  status `Chip`; every state has its own label and its own icon. Renders the
  state the API computed; never derives one from times. Logic:
  `lib/tutoring/bookingStatus.ts`.

## C-21 — Notes thread
`notes-thread.tsx` — `NotesThread({ notes, viewer, canPost, frozen, zone, zoneLabel, onPost, onReport, ... })`
- Notes oldest first with author label and tutor-zone time; plain text only,
  never auto-linked. A hidden note reads "Removed by Lemely" and has no Report
  button. Fixed line "Notes can be reported. Lemely staff read notes only when
  one is reported."; a tutor's composer always adds "This student's parents can
  read these notes."; a frozen thread shows "Notes are paused while Lemely looks
  at a report." and no composer. A parent's thread is read-only but reportable.
  What the foot shows is decided by `notesComposerState` (tested), not by the
  component. `onPost` must return a promise (`mutateAsync`): the box clears on
  success and keeps the text on a rejection.
- A refused contact detail reads "To keep everyone safe, keep contact details
  off Lemely." in the composer (the SPEC §d sentence points at the session
  notes, which would be circular here) and sits on the field; any other
  failure is an alert line under it. Every other free-text sheet uses the SPEC
  §d sentence. Copy: `lib/tutoring/safetyNoticeCopy.ts`
  (`NOTES_CONTACT_DETAILS_MESSAGE`, `CONTACT_DETAILS_MESSAGE`).

## C-22 — Rating summary
`rating-summary.tsx` — `RatingSummary({ rating })`
- "4.6 · 12 students" (one decimal) with one star glyph, or a "New" pill below
  three students; never a row of stars. The whole thing is one `role="img"`
  with a full-sentence label. A "rated" rating with no average or fewer than
  three students is shown as New. Logic: `lib/tutoring/ratingLabel.ts`.

## C-23 — Tutor card
`tutor-card.tsx` — `TutorCard({ tutor, to, headingAs })`
- Public name, headline, C-22, subject tags (`SubjectTag`), ways to meet as
  icon plus word, and the area. With `to`, the name is a link stretched over the
  whole card. Shows only `TutorCard` fields, so it is safe on the open web.

## C-24 — Safety notice sheet
`safety-notice-sheet.tsx` — `SafetyNoticeSheet({ open, onAcknowledge, pending, error, onNotNow?, documentsSeen? })`
- The first-booking notice on `Modal`, not dismissible: no close control, no
  Escape, no scrim click; the one "I understand" button calls `onAcknowledge`
  (S15). Title, five paragraphs and button are fixed by the SPEC and parsed from
  it by `safetyNotice.test.ts`. The five paragraphs are the `Modal`
  `description` (the dialog's `aria-describedby`), because `Modal` focuses the
  button on open and a screen-reader user must hear the notice first.
- A secondary "Not now" (`onNotNow`) closes the sheet and leaves S-35 for the
  tutor's profile without acknowledging; booking still needs the acknowledgement
  (the server answers 409 `safety_notice_required`). The sentence "Lemely looked
  at documents they uploaded." shows only when `documentsSeen` is true.

## Report and block sheets (T15)
- `web/src/components/tutoring/report-sheet.tsx` —
  `ReportSheet({ open, onClose, targetType, targetLabel, onSubmit, pending, error, sent })`.
  One sheet for every Report: reason (required, the seven `reportreason`
  values; the disputed outcome only on a booking), optional words (1000
  characters, the database limit, tested against migration 0050), the helpline
  beside a safety concern, a "Report sent" view that keeps the helpline after a
  safety concern. A failed send (duplicate report, rate limit) is an alert line,
  not an error on the optional words.
- `web/src/components/tutoring/block-sheet.tsx` —
  `BlockSheet({ open, viewer, counterpartName, onConfirm, onCancel, pending, error })`.
  Lists the effects of a block (SPEC §a.2) before the button; not dismissible
  by accident; "Block" and "Don't block". A block ends sight of progress
  through the tutoring pages only: the copy says that a school class the tutor
  teaches still shows the class progress, and a student is told their grades
  stop counting in that tutor's results. Both built on `Modal` (focus moves in,
  is trapped, and returns on close), with copy in `safetyNoticeCopy.ts`.

## Session view, review form and stop-sharing sheet (T23)
- `web/src/components/tutoring/session-detail-view.tsx` —
  `SessionDetailView({ booking, viewer, tutorHref, countingHref, cancel, complete, reviews, notes, safetyNotice })`.
  S-37 and P-06 (SPEC §d) share it: it draws one booking for a `"student"` or
  `"parent"` viewer, and every role-specific write comes in as a prop (`cancel`,
  `complete`, `reviews`, `notes.post`, `safetyNotice`), so the parent screen
  supplies the parent hooks and leaves out what a parent does not have. Controls
  come from `sessionActions` (`allowedActions`; a parent also needs
  `requestedBy === "parent"`), never from the state. Inside 24 hours it says why
  there is no Cancel; a tutor's late cancellation shows their reason as plain
  text; a system cancellation reads "This session was cancelled by Lemely." and
  never the stored reason (SPEC §i.8). A meeting link is an anchor only for an
  http(s) address, with `rel="noopener noreferrer"`. Reporting (R1) is inside the
  view. C-21 is composed with the C-24 gate: a student's first note waits for the
  notice when the settings say it is unread (the draft stays in the box), and
  the server's 409 `safety_notice_required` brings the sheet up as well. Offline,
  Cancel and Mark as completed are disabled with the reason. Exports its prop
  types (`SessionAction`, `SessionReviewActions`, `SessionNotesInput`,
  `SessionSafetyNotice`). Logic and every sentence: `lib/tutoring/sessionView.ts` (including the
  `usePagedItems` "show more" hook shared by S-36, the notes and the S-38 log).
- `web/src/components/tutoring/review-form.tsx` —
  `ReviewForm({ mode: "create" | "edit", initialStars, hasText, onSubmit, onCancel, pending, error })`.
  Native radio group for the stars (44 px targets, filled shape plus "n of 5
  stars", arrow keys), optional text (1000 characters), the SPEC privacy line.
  Edit sends only what changed (the booking carries the stars, not the old text,
  so the box means "replace" and "Remove my review text" clears it).
- `web/src/components/tutoring/stop-sharing-sheet.tsx` —
  `StopSharingSheet({ open, grant, onConfirm, onCancel, pending, error })`.
  Not dismissible by accident; the class line appears only when
  `alsoTeachesClasses` has a name in it, and the "still counted in their results"
  line is always there (SPEC §d S-38). Copy: `lib/tutoring/accessView.ts`.

## Mobile number components (C-25..C-26, UD-11)
Every account carries a mobile number. The server accepts mobile numbers only and
checks format only (libphonenumber, region EG), never by text message, so the copy
says "mobile number" throughout. Client rules live in `lib/phone.ts` (tested): the
"+20" default, a lenient shape check, and the mapping of the server's
`phone_required` / `phone_invalid` 422 codes to our own sentences. Match on the
code, never on the server's message.

The client never refuses a number the server would store. It strips invisible
formatting marks (any `\p{Cf}`: U+200E/F, U+202A-E, U+2066-9), reads a full-width
plus as `+`, ignores trailing punctuation, does not count a leading `00` as digits,
and refuses only empty input, letters, `;`, fewer than 7 digits and over 40
characters. `cleanPhoneInput` is what every payload sends. A differential run of
1006 inputs (every region's example mobile in four shapes plus hand-picked
edge cases) against `lemely.core.phone.validate_phone` found no number the server
stores that the client refuses.

## C-25 — Mobile number input
`web/src/components/ui/phone-input.tsx` —
`PhoneInput({ value, onValueChange, onBlur?, label?, hint?, error?, ...InputProps })`
- A labelled `Input` (never a copy of it) with `type="tel"`, `inputMode="tel"` and
  `autoComplete="tel"` fixed. "+20" shows in front of the number until the person
  types their own code (a leading `+` or `00`, in Latin, Arabic-Indic or Persian
  digits, or a bare 12-digit `20...` number); there is no country picker. The
  prefix sits in `Input`'s decorative `leadingIcon` slot, so the default country is
  carried to assistive technology by the hint ("Egypt (+20) is assumed. Elsewhere,
  start with + and the country code."), which `Input` ties to the field.
- The default label is "Mobile number". On blur the value is cleaned (invisible marks
  removed, full-width plus fixed), a leading national zero is dropped from view and
  the tidied value is passed to `onBlur`, so the caller validates what is on screen. Validation stays
  with the caller (`validatePhoneField`), on blur and on submit, never per keystroke.
- Used by sign-up (student, teacher, and the parent's last step) and by C-26.

## C-26 — Mobile number entry form and banner
- `web/src/components/phone-entry-form.tsx` —
  `PhoneEntryForm({ onSaved?, submitLabel?, autoFocus?, hint?, hideLabel?, onCancel? })`.
  A small form of its own: `PhoneInput` plus a primary button, saving through
  `PUT /api/me/phone` (`usePutPhone`, which updates the cached profile). A server
  `phone_required` / `phone_invalid` lands on the field and returns focus to it; any
  other failure (offline, 5xx) is an alert line under the button. Mounted in the
  profile card (`Mobile number` row, form shown directly when none is on file, a
  value with Change when there is one) and inline in `PlansView` when checkout
  answers 422 `phone_required` ("Add your mobile number to continue", then the same
  checkout is retried once the number is saved).
- `web/src/components/ui/phone-banner.tsx` — `PhoneBanner()` and
  `PhoneBannerView({ to, onDismiss? })`. The layouts mount `PhoneBannerSlot`
  (`phone-banner-slot.tsx`, in the shell chunk, a few lines) under `VerifyEmailBanner`;
  it lazy-loads the banner only when the profile says the number is missing. The
  dismiss button is a 44px target and focus moves to `#main-content` when it goes.
  The verify-email strip's construction. Shows only when the profile says
  `phoneMissing === true`; never pinned (nothing is locked for want of a number);
  dismissible for the visit (`sessionStorage`); hidden on the profile screen itself.
  Rules in `lib/phoneBanner.ts` (tested). Links to `/student/settings`,
  `/teacher/settings` or `/settings/profile` by role.

## C-27 — Price-change banner
`components/billing/price-change-banner.tsx` — `PriceChangeBanner({ notice, plansHref, teamHref, onCancel })`
- The payer's notice that the plan's terms are changing, on the billing page above the
  plan card. Neutral surface and icon, like the debt notice: news, not an error.
- `notice` comes from `priceChangeNotice()` in `lib/priceChange.ts` (all copy and the
  seats-to-remove arithmetic live there, tested). Variants: `move` (new price and date, a
  "Cancel at period end" action), `ends` (the plan ends instead of moving, "See plans") and
  `ended` (the platform already scheduled the end). A teacher whose team is larger than the
  new plan is told how many students to remove, with "Manage seats".
- Allowance sizes are never stated (spec §2.1); the server says only bigger or smaller.

## Toggle — `choice` variant, `chip` size (landing waitlist form)
- `web/src/components/ui/toggle.tsx` — `<Toggle variant="choice" size="chip" pressed onPressedChange>`.
- Added for the landing waitlist form's wrapping option sets (levels, subjects, exam
  boards, sessions). No new primitive: `Toggle` already carries the right semantics
  (`aria-pressed`, `data-state`), and `ToggleGroup` is a joined segmented control that
  does not wrap, so the existing toggle gained one variant and one size.
- `choice`: outline at rest, filled `primary` when on, so "picked" never reads as hover.
  `chip`: 44px high, 12px radius, 16px side padding.
- The "Other" subject opens `portals/marketing/waitlist/SubjectPicker.tsx`, an ARIA
  combobox over a multiselectable listbox (44px options, `aria-activedescendant`,
  Esc closes the picker before the dialog). It is waitlist-specific, not a catalogue
  primitive.

## ThemedSelect — scan flow single-select (L6 Task 17)
- `web/src/components/scan/ThemedSelect.tsx` —
  `ThemedSelect({ label, value, options: {value,label}[], onChange, disabled?, defaultOpen? })`.
- A themed ARIA listbox that replaces the native `<select>` in the scan sheets (the shared
  `ui/select.tsx` stays native for other screens). Opens in flow under the trigger, so a
  bottom sheet cannot clip it. Keys: arrows, Home/End, Enter/Space pick, Esc closes the list
  only (not the sheet), Tab closes. 44px trigger and options, logical edges for RTL, tokens only.

## Listbox select (themed single-choice picker)
- `web/src/components/ui/listbox-select.tsx` — `ListboxSelect({ label, options, value, onChange, children, triggerClassName, className, align, defaultOpen })`;
  keyboard rules in `web/src/lib/listboxModel.ts` (pure, unit-tested).
- Replaces the OS-native `<select>` picker where a dropdown must match the design (standing rule). WAI-ARIA select-only
  combobox: a real `<button role="combobox">` named by `label` (its content is the value), focus stays on it, the active
  option is named by `aria-activedescendant`. Arrows open then move (no wrap), Home/End, Enter/Space open then choose,
  Escape closes with focus kept, Tab closes without choosing (choosing can navigate). 44px options, logical edges
  (`align="end"` default), `lm-in` entry under `motion-safe`.
- Small lists only: no typeahead, scrolling engine or virtualisation. First user: the parent `ChildSwitcher`. `Select`
  (native) stays for long lists and forms where the OS picker is the better control.

## Keep your place — the order step and the check screen (scan flow)
Owner decisions 109, 110, 117. Adding a page appends to the same scan and lands on the order step; the check screen shows
every page; Change paper and Upload mark scheme keep the pages. Same rules for students and teachers. Gallery of every
state: `web/dev-previews/keep-your-place.html` (`npm run preview:kit`, `?theme=dark`).
- `web/src/components/scan/PagesReview.tsx` — "Check the order" (A2): a summary strip (`OrderSummary`), a list of `OrderRow`s
  and, from 1180px, a preview panel of the selected page with Move earlier, Move later and Looks right. Props `onMove`,
  `onSort`, `onUnsort`, `onPlace`, `expectedPages`, `tip`. A page moves by dragging its grip (a mouse or pen) or by
  holding the row (a finger, 350ms), and always by its Move earlier / Move later buttons; a live region says where it went.
- `OrderRow.tsx` — `OrderRow` (grip, thumbnail that opens Fix crop, "Page 5 / Moved up from 7", two 44px arrows; a moved
  page is tinted with an arrow and words, an unclear one with a question mark and words, never colour alone) and `GhostRow`
  ("Add page", then "Not added yet" rows while the paper still lacks pages).
- `OrderNotes.tsx` — `OrderSummary` ("Sorted by page number", Undo / Sort again, a strip of the numbers), `WhichPage` (D2:
  "We couldn't read the number on one page", numbered buttons, one tap places it), `AddPagesTip` (D1: Binny, three steps from
  `redesign/Walkthrough`, Got it; shown once per device, student Binny or the teacher head crop, never over content).
- `CheckPages.tsx` — every page on the check screen, five across (`PageTiles dense`). Pages added since the paper was first
  checked get a ring, a halo that pulses (opacity only) and a New tag, plus a "3 new" chip and a screen-reader line, until the
  student confirms (B1). "Review order" goes back to the order step. While the paper is being changed the panel reads
  "9 pages · kept" with a tick.
- `PaperPicker.tsx` — C1: the paper card opens into the picker where it stands (four `ThemedSelect`s and a year), with the
  pages kept on screen, "Use this paper" and "Cancel". It replaces the old bottom sheet (`ChangePaperSheet`, removed).
- `MarkingBoard.tsx` `PageTiles` gained `fresh` (places to mark New) and `dense` (five across).
- Logic, all pure and unit-tested: `lib/scan/captureModel.ts` (`move`, `sort`, `unsort`, `place`, `numbers`, `sent`,
  `pagesChanged`), `lib/scan/pageOrder.ts` (what each page says about itself, the moved-page rule, new pages),
  `lib/scan/usePageDrag.ts` (the drag), `lib/scan/pageNumbers.ts` (the reader seam, below), `lib/scan/paperChoice.ts`.
- The sort needs a reader for the number printed on a page. None exists yet: `installPageNumberReader(reader)` takes one.
  With none installed the order step is a plain list the student reorders by hand and says nothing about sorting: no
  "Sorted by page number" card, no "In order" under a page nobody has checked (`statusLine(fact, read)` is empty until a
  number has been read), no printed-number row, no sort step in the walkthrough.
- Re-sending after pages change: `lib/scan/flowMachine.ts` keeps the id of the copy already sent (`replacedCopy`), and the
  student screen removes it with `DELETE /api/student/uploads/{id}` once the new copy is saved. The server removes only a
  scan no marking run has claimed; a marked or marking paper is a 409 and is never deleted this way.

## Known follow-ups for the P2.5.3 retrofit
- Two pre-token-system components duplicate new library components and
  should be deleted in favor of the new ones once screens are retrofitted:
  `web/src/portals/student/components/viz.tsx::Bar` (superseded by C-3/C-8)
  and `web/src/portals/student/components/BoundaryRail.tsx` (hardcoded
  `oklch()` gradient, superseded by C-3 `boundary-bar.tsx`).
- No `--color-on-error` token is exposed from `index.css`; `xp-streak.tsx`
  used `text-white` directly where that was needed. Revisit if more
  components need an on-error text color — may be worth promoting to a
  named token rather than repeating the literal.
- Weakness-chip severity (C-5) and the state-view error tone default (C-11)
  both reuse existing tokens (`t3`/`warn`/`err`) rather than adding new
  dedicated ones — call out if a genuine gap surfaces during retrofit.
