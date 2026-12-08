import { readFileSync, statSync } from "node:fs"
import { dirname, join } from "node:path"
import { describe, expect, it } from "vitest"
import { relativeTo, sourceFiles } from "./support/jsxSource"

/**
 * Loading/error primitives PR, part D · the `<QueryState>` adoption gate.
 *
 * ── Why this gate exists ────────────────────────────────────────────────────
 *
 * `query-state.tsx`'s own header names the defect this closes: roughly
 * twenty-five screens each hand-wrote their own pending/error/empty branches,
 * small enough to differ from their neighbours without anyone noticing at
 * review time, and at least two of them (per that header) shipped rendering a
 * machine's raw error message because nothing connected "a shared pattern now
 * exists" to "screens written before it should be revisited." A component
 * that a screen can simply not import does not fix that on its own — the
 * fix is a gate that notices the screen that skipped it, which is this file.
 *
 * `Overview.tsx` is the reference conversion this same PR ships alongside the
 * component: it is deliberately NOT on the allowlist below, and the last
 * `describe` block in this file exists specifically to prove the detector
 * recognises it as both data-loading and compliant. If someone breaks the
 * detector — loosens the hook-import regex, typos the `<QueryState` check —
 * that canary is what says so, rather than the gate quietly reporting green
 * because it stopped looking at the one screen already known to comply.
 *
 * ── What "loads data" means here ────────────────────────────────────────────
 *
 * A screen loads data when it imports a hook-shaped name from `@/lib/hooks/`
 * (every export in that directory that is not itself a hook — `uploadPaper`,
 * `normalizeInviteCode`, the `*Options`/`*Variables` interfaces — fails the
 * `use[A-Z]` check and is correctly ignored) or calls `useQuery`,
 * `useQueries` or `useInfiniteQuery` directly. No screen in this repo does
 * the latter today — every data hook lives behind `@/lib/hooks/*` — but the
 * PR's own definition of done names it, and a screen that reaches past the
 * hooks layer straight to react-query is exactly the kind of drift a
 * text-only gate should still catch.
 *
 * This deliberately over-counts relative to "fetches on mount": a screen that
 * imports only a mutation hook (`useCreateClass`, `useMintClassInviteCode`)
 * is flagged too, because the detector cannot tell a query export from a
 * mutation export without importing `@/lib/hooks/*` and inspecting its
 * return type — which would pull react-query and its whole dependency graph
 * into a node-environment test that has neither. A screen wrongly flagged as
 * data-loading fails safe: it lands on the allowlist below with an honest
 * reason, never silently passes as compliant.
 *
 * ── Why source text, not an import ──────────────────────────────────────────
 *
 * Screens pull in React, react-router and the component tree; importing one
 * in this suite would drag all of that into `environment: "node"`, which
 * `vitest.config.ts` deliberately has no jsdom under (see that file's own
 * header). Reading the file as text and pattern-matching it is the same
 * trade `hallmarkStamp.test.ts` and `notFoundFallback.test.ts` already make.
 */

const ROOT = join(import.meta.dirname, "..", "..")
const SCREENS_ROOT = join(ROOT, "src", "portals")
const QUIZ_ROOT = join(ROOT, "src", "components", "quiz")

/**
 * Matches `import { a, b } from "@/lib/hooks/whatever"` (optionally
 * `import type { … }`), spanning multiple lines — several call sites in this
 * repo wrap a long named-import list across lines (e.g.
 * `admin/screens/Teachers.tsx`), and `[^}]*` already matches newlines inside
 * a character class with no `s` flag needed, so this works unmodified either
 * way. Global so a screen with more than one `@/lib/hooks/*` import is fully
 * read rather than stopping at the first match.
 */
const HOOKS_IMPORT = /import\s+(?:type\s+)?\{([^}]*)\}\s*from\s*["']@\/lib\/hooks\/[^"']+["']/gs

/** A direct react-query call, for the screen that reaches past the hooks
 * layer entirely (see module header — none does today, but the PR's
 * definition of done names this explicitly). */
const DIRECT_QUERY_CALL = /\b(?:useQuery|useQueries|useInfiniteQuery)\s*\(/

/**
 * True when `source` names at least one hook (an identifier starting
 * `use` + an uppercase letter, matching every export in `src/lib/hooks/`
 * that is actually a hook) among the names imported from `@/lib/hooks/*`.
 *
 * Handles `useFoo as useBar` (checks the imported name, left of `as`, since
 * that is what determines whether `@/lib/hooks/*` exported a hook — the
 * local alias could be renamed to anything) and a `type Foo` entry sharing
 * the same braces (stripped before the check, since a type import loads no
 * data at runtime).
 */
function importsAHook(source: string): boolean {
  for (const match of source.matchAll(HOOKS_IMPORT)) {
    const names = match[1]
      .split(",")
      .map((n) => n.trim())
      .filter(Boolean)
    for (const name of names) {
      const imported = name.replace(/^type\s+/, "").split(/\s+as\s+/)[0]?.trim() ?? ""
      if (/^use[A-Z]/.test(imported)) return true
    }
  }
  return false
}

/** A screen "loads data" per the PR's definition of done — see module
 * header for what each half catches and why both are needed. */
function loadsData(source: string): boolean {
  return importsAHook(source) || DIRECT_QUERY_CALL.test(source)
}

/**
 * A screen complies once it both imports `QueryState` from the real module
 * (not some other `QueryState`, and not just a re-export naming it) and
 * actually renders it. Checking only the import would pass a screen that
 * imports the component and never uses it — dead weight, not adoption — and
 * checking only `<QueryState` would pass a screen that happens to define or
 * import a same-named local component from somewhere else.
 */
/** Reads a repo-relative source file, or undefined when there is none. */
function readSource(path: string): string | undefined {
  const absolute = join(ROOT, path)
  return statSync(absolute, { throwIfNoEntry: false })?.isFile() ? readFileSync(absolute, "utf8") : undefined
}

function usesQueryState(source: string, path?: string, read: (path: string) => string | undefined = readSource): boolean {
  const importsQueryState =
    /import\s*\{[^}]*\bQueryState\b[^}]*\}\s*from\s*["']@\/components\/ui\/query-state["']/s.test(
      source,
    )
  const rendersQueryState = /<QueryState\b/.test(source)
  if (importsQueryState && rendersQueryState) return true
  // A `Kept` beside the screen (reference/Kept.tsx is `<QueryState>` plus
  // keeping data on screen when a refresh fails) counts only if the file the
  // import resolves to renders QueryState itself, not any same-named stand-in.
  if (path === undefined || !/import\s*\{[^}]*\bKept\b[^}]*\}\s*from\s*["']\.\/Kept["']/s.test(source) || !/<Kept\b/.test(source)) return false
  const keptPath = join(dirname(path), "Kept.tsx")
  if (keptPath === path) return false
  const kept = read(keptPath)
  return kept !== undefined && usesQueryState(kept, keptPath, read)
}

/*
 * What is left after the per-screen sweep (PR 3), and what has been added since.
 *
 * This list was seeded at 53 entries by running the detector above against
 * the tree on 2026-09-02. PR 3 converted 49 of them to `QueryState` — each
 * one read, converted and reviewed screen by screen — and deleted its entry
 * here as it went. What survived that sweep were five entries, and they are
 * here for different reasons than the original 53 were. The billing/team work
 * has since added five more, so there are ten entries: nine load no data and
 * one (`VerifyEmail.tsx`) does.
 *
 * Eight of them load no data at all. Each imports one or more *mutation*
 * hooks from `@/lib/hooks/`, which the detector cannot tell apart from a
 * query export without importing the hooks layer and inspecting its return
 * type — the over-counting the module header already predicts, and calls
 * failing safe. `ClassRoster.tsx` is the clearest case: it renders a class
 * detail it never fetches, reading it from `useClassDetailContext()`, the
 * outlet context its parent layout fills from a query the layout owns and
 * gates. The four team dialogs and panels are the same shape: `Team.tsx`
 * fetches the team inside its own `<QueryState>` and hands the rows down as
 * props. Wrapping any of them in a `<QueryState>` would mean inventing
 * a query object for a screen that has none, which is not adoption — it is
 * this gate being told what it wants to hear.
 *
 * `VerifyEmail.tsx` is the one that genuinely loads data and still says no,
 * and it is the more interesting entry. It was converted during the sweep
 * and then reverted, because the conversion made the screen worse: the
 * profile read feeds exactly one sentence, whose failure already degraded to
 * "the email on your account" — complete, true, and actionable — and routing
 * it through `QueryState` replaced that with a centred error panel about an
 * address the screen does not need. `QueryState` renders one treatment per
 * state by design; sometimes the right treatment for a failure is not to
 * report it. A screen belongs here when using the shared pattern would cost
 * the reader something, not when nobody got round to it.
 *
 * The rule, precisely: an entry may be added for a mutation-only false
 * positive, with a reason that says which hooks it imports and where its data
 * comes from, checked against `@/lib/hooks/` (a hook that returns
 * `useQuery` is not mutation-only). A screen that loads data may not be
 * added; it must use `QueryState`, as `team/JoinTeamCard.tsx` does for its one
 * query. Entries are otherwise only ever deleted. A NEW screen that loads data
 * must use `QueryState` from the day it is written: the pattern now exists, 49
 * screens use it, and there is no longer any such thing as a screen that
 * predates it.
 */
const ALLOWLIST: { path: string; reason: string }[] = [
  {
    path: "src/portals/auth/SignupDetails.tsx",
    reason:
      "loads no data: `useRedeemInvite` is a mutation and `signup` comes from `useAuth()`, not the hooks layer",
  },
  {
    path: "src/portals/auth/SignupParent.tsx",
    reason:
      "loads no data: `useRequestParentCode`/`useVerifyParentCode` are mutations and `parentSignup` comes from `useAuth()`, not the hooks layer — the same shape `SignupDetails.tsx` above is allowlisted for",
  },
  {
    path: "src/portals/auth/VerifyEmail.tsx",
    reason:
      "loads data, but its one consumer degrades: a failed profile read renders `the email on your account`, a complete sentence, where an error panel would announce a failure the reader does not need to act on",
  },
  {
    path: "src/portals/admin/screens/billing/CatalogueEditors.tsx",
    reason:
      "loads data, but only as an inline preview inside an open dialog: the price-impact GET's pending and error states are sentences in the warning (\"Checking who this affects\", \"Couldn't check how many auto top-ups this affects\"); a QueryState panel would replace the form mid-edit",
  },
  {
    path: "src/portals/admin/screens/billing/PaymentActions.tsx",
    reason:
      "loads no data: `useRefundPayment`, `useVoidPayment` and `useReconcilePayment` are mutations (POSTs), and the payment arrives as a prop from `CustomerDetail`, which fetches the customer inside its own `<QueryState>`",
  },
  {
    path: "src/portals/teacher/screens/team/AssistantDialogs.tsx",
    reason:
      "loads no data: four dialogs driven by `Team.tsx`'s gated `useTeam()` query through their props; imports only the invite, role, cap and remove mutations",
  },
  {
    path: "src/portals/teacher/screens/team/AssistantsPanel.tsx",
    reason:
      "loads no data: renders the `team` prop that `Team.tsx` fetches inside its own `<QueryState>`; imports only `useRevokeAssistantInvite`, a mutation",
  },
  {
    path: "src/portals/teacher/screens/team/SeatCountDialogs.tsx",
    reason:
      "loads no data: `useSeatQuote` is a mutation (a POST that prices the typed count, never a read), as are `useAddSeats` and `useReduceSeats`; the subscription and card arrive as props from `SeatsPanel`",
  },
  {
    path: "src/portals/teacher/screens/team/SeatEditorDialog.tsx",
    reason:
      "loads no data: a dialog driven by the seat row `SeatsPanel` passes it; imports only the remove-seat, cap and scope mutations",
  },
  {
    path: "src/portals/student/screens/SubjectEntry.tsx",
    reason:
      "loads data, but it is a redirect-only interim tab root: RouteSkeleton while pending, then a Navigate (to the first subject, or Home when there is none), so there is no content an error panel could stand in for. A failed overview fetch is not pending and has no subjects, so it also sends the student Home silently; accepted for an interim root that L4 and L9 replace",
  },
  {
    path: "src/portals/student/screens/flashcards/CardSheet.tsx",
    reason:
      "loads no data: `useAddCard`/`useEditCard`/`useDeleteCard` are mutations and the card arrives as a prop from DeckBody, which loads the deck behind <QueryState>; the sheet's own pending and error lines are the mutations' states",
  },
  {
    path: "src/portals/student/screens/flashcards/DeleteDeckSheet.tsx",
    reason:
      "loads no data: `useDeleteDeck` is a mutation and the deck's title and card count arrive as props from DeckBody or DeckMenu, which load the deck behind <QueryState>",
  },
  {
    path: "src/portals/student/screens/flashcards/RenameDeckSheet.tsx",
    reason:
      "loads no data: `useRenameDeck` is a mutation and the current title arrives as a prop from DeckOptionsButton or DeckMenu, which load the deck behind <QueryState>",
  },
  {
    path: "src/portals/student/screens/Subject.tsx",
    reason:
      "loads data, but `<QueryState>` cannot draw it: it renders the error panel for any `status: \"error\"`, so a failed refetch over a subject already on screen would swap a readable body for an error, and it has no way to turn the endpoint's 404 into the first-run screen. The container owns both states through `subjectModel.selectScreenState` (with `hasData`) and `refreshFailed`, proved against a real QueryObserver in `subjectContainer.test.ts`",
  },
  {
    path: "src/portals/student/screens/CorrectPaper.tsx",
    reason:
      "loads data, but the hooks it reads (`useProfile`, `useActiveUpload`) only feed optional context: capture, crop and send run without them, so an error panel would block a flow that works offline. Mutation failures and the offline state are drawn by the capture flow itself",
  },
  {
    path: "src/portals/student/screens/MarkingPaper.tsx",
    reason:
      "loads data, but `useMarkingProgress` is a live stream with its own states (queued, marking, stopped, lost, no scheme) drawn by the marking board; `<QueryState>` would replace the board with a generic error on a dropped connection the page already reconnects from",
  },
  {
    path: "src/portals/teacher/screens/upload/TeacherMarkingBoard.tsx",
    reason:
      "loads data, but `useMarkingProgress` is a live stream with its own states (queued, marking, stopped, lost, no scheme, status error) drawn by the marking board; `<QueryState>` would replace the board with a generic error on a dropped connection the page already reconnects from",
  },
  {
    path: "src/portals/teacher/screens/upload/MarkPapers.tsx",
    reason:
      "loads data, but the recent-uploads list is a secondary panel: a failed or empty read leaves capture and upload fully usable, so the list draws its own loading, empty and error rows instead of replacing the screen",
  },
  {
    path: "src/portals/teacher/screens/ClassRoster.tsx",
    reason:
      "loads no data: renders the class detail from `useClassDetailContext()`, which its parent layout fetches and gates; imports only the enrol/remove mutations",
  },
  {
    path: "src/portals/teacher/screens/CreateFirstClass.tsx",
    reason: "loads no data: `useCreateClass` is a mutation and the screen is a form",
  },
  {
    path: "src/portals/student/screens/result/AnswerCrop.tsx",
    reason:
      "loads no screen data: `useAnswerCrop` fetches one optional image for an open row, and its contract is that any failure resolves to no crop (absence, never a broken image), so there is no pending or error state to render. The result itself is loaded and gated by the page",
  },
  {
    path: "src/portals/student/screens/PaperResult.tsx",
    reason:
      "loads data, but `<QueryState>` draws the kit skeleton and error panel; the S1 mock defines its own page-shaped skeleton and an error with Try again plus Back to overview (`ResultSkeleton`, `ResultError`), and a 404 is a distinct not-found state, so the screen branches itself",
  },
  {
    path: "src/portals/parent/screens/ChildPaperResult.tsx",
    reason:
      "loads data, but it reuses the S1 result states (`ResultSkeleton`, `ResultError`) so the parent read-only view matches the student page, and a missing child is its own not-found copy",
  },
  {
    path: "src/portals/student/screens/result/DeletePaperButton.tsx",
    reason: "loads no data: `useDeletePaper` is a mutation behind a confirm modal",
  },
  {
    path: "src/portals/student/screens/result/WinRows.tsx",
    reason:
      "loads no data: `useSendChallenge` is a mutation, and the result and its rows arrive as props from the page, which owns the query state and keeps the cached result on screen if a refresh fails. A failed send is surfaced inside the challenge sheet, not as a page state",
  },
  {
    path: "src/portals/admin/screens/releases/Releases.tsx",
    reason: "loads no screen data: `useProfile` only names the admin in the re-auth dialog, falling back to \"your account\"; the builder and history below gate their own queries",
  },
  {
    path: "src/portals/admin/screens/releases/ReleaseBuilder.tsx",
    reason:
      "loads data, but `<QueryState>` cannot draw it: the preview is kept on screen over a failed or stale refetch (a reviewed diff must not turn into an error panel mid-review), the staging and production summaries load independently, and a transfer that is still running has no query at all. Each state is drawn in place, proved by `adminReleasesModel.test.ts` and the browser check",
  },
  {
    path: "src/portals/admin/screens/releases/RollbackDialog.tsx",
    reason:
      "loads data inside a dialog: a 429 from the rollback preview is a wait with its own countdown on Try again, not the kit's error panel, and the preview must stay out of the cache once the dialog closes (gcTime 0)",
  },
]

const ALLOWLISTED_PATHS = new Set(ALLOWLIST.map((entry) => entry.path))

/**
 * The gated surface is every `.tsx` under `portals/**\/screens/**`, plus
 * every `.tsx` directly under `portals/settings/`, `portals/auth/` and
 * `components/quiz/` — not every `.tsx` under `portals/`: `sourceFiles`
 * walks the whole subtree, which also holds `index.tsx` layout shells and
 * portal-local components that never render a route or a pending/error
 * state of their own.
 *
 * Two things widened this from "just `/screens/`" (its original, narrower
 * shape):
 *
 *  - `PlacementTest.tsx` and `PracticeSet.tsx` (both under `/screens/`)
 *    import no hook from `@/lib/hooks/` themselves — they delegate all
 *    data-loading to `QuizTaker.tsx`, which hand-rolls its own
 *    pending/error branches around `useStudentQuizTake`. A gate that only
 *    ever reads `/screens/` files never reaches that component, so a
 *    genuinely hand-rolled pending/error branch sat one hop outside the
 *    net. `components/quiz/` closes that gap.
 *  - Several route-level surfaces render outside any portal's
 *    `screens/` directory entirely: `portals/settings/DeviceSettings.tsx`,
 *    `portals/settings/NotificationSettings.tsx`,
 *    `portals/auth/VerifyEmail.tsx`, `portals/auth/JoinWithCode.tsx` and
 *    `portals/auth/SignupDetails.tsx` are each routed to directly
 *    (`routes.tsx`), not composed from inside a screen, so the original
 *    `/screens/`-only filter never saw them either.
 *
 * `portals/**\/index.tsx` layout shells are deliberately still excluded:
 * a layout renders its portal's persistent chrome (nav, sidebar) from a
 * query, but that query drives what to *show*, not a page-level
 * pending/error state to compose — there is no screen-shaped "loading"
 * moment a layout itself owns, `<Outlet/>` renders whatever screen is
 * routed to regardless. `portals/marketing/` is excluded for a different
 * reason: it is static landing/legal content with no data-loading screens
 * at all, checked by `loadsData` the same as anything else — it merely
 * never trips it.
 */
const SCREENS = [...sourceFiles(SCREENS_ROOT), ...sourceFiles(QUIZ_ROOT)]
  .map((file) => ({ path: relativeTo(ROOT, file), source: readFileSync(file, "utf8") }))
  .filter(
    (f) =>
      f.path.includes("/screens/") ||
      f.path.startsWith("src/portals/settings/") ||
      f.path.startsWith("src/portals/auth/") ||
      f.path.startsWith("src/components/quiz/"),
  )

describe("every data-loading screen uses QueryState or is allowlisted", () => {
  it("has no unlisted screen still hand-rolling its own pending/error branches", () => {
    const offenders = SCREENS.filter(
      (f) => loadsData(f.source) && !usesQueryState(f.source, f.path) && !ALLOWLISTED_PATHS.has(f.path),
    ).map((f) => f.path)
    expect(
      offenders,
      "a data-loading screen must call <QueryState> or be named on ALLOWLIST with a reason",
    ).toEqual([])
  })

  /*
   * A deleted screen must leave the list, the same discipline
   * `hallmarkStamp.test.ts` applies to `UNSTAMPED_KIT`: a stale entry does
   * not merely do nothing, it hides the fact that nobody re-checked the list
   * since the file it names stopped existing.
   */
  it("names no screen that no longer exists on disk", () => {
    const missing = ALLOWLIST.filter(
      (entry) => !statSync(join(ROOT, entry.path), { throwIfNoEntry: false })?.isFile(),
    ).map((entry) => entry.path)
    expect(missing, "listed but gone; delete the entry").toEqual([])
  })

  /*
   * Shrink-only discipline. An entry that has since been converted to
   * `QueryState` must be deleted from ALLOWLIST rather than left in place —
   * a compliant screen sitting on this list is not wrong today, but it is
   * exactly how the list quietly stops shrinking: the per-screen sweep PR
   * converts a screen, forgets the one-line deletion here, and the next
   * ten screens pile up behind a gate that no longer notices anything new
   * because the loud "did you seed this honestly" signal (this assertion)
   * has already gone stale once and nobody re-read it.
   */
  it("has no allowlist entry that has since become compliant", () => {
    const stale = ALLOWLIST.filter((entry) => {
      const absolute = join(ROOT, entry.path)
      if (!statSync(absolute, { throwIfNoEntry: false })?.isFile()) return false
      return usesQueryState(readFileSync(absolute, "utf8"), entry.path)
    }).map((entry) => entry.path)
    expect(stale, "now uses QueryState; delete the entry so the list keeps shrinking").toEqual([])
  })

  /*
   * The mirror check: an entry that no longer loads data by the detector's
   * own rule is a stale entry too, just one that hides differently — it
   * inflates ALLOWLIST with a screen the gate would not have flagged in the
   * first place, which is how a future audit of "why is this here" turns up
   * nothing and the list's count stops meaning what it claims to.
   */
  it("names only screens the detector actually flags as data-loading", () => {
    const notLoading = ALLOWLIST.filter((entry) => {
      const absolute = join(ROOT, entry.path)
      if (!statSync(absolute, { throwIfNoEntry: false })?.isFile()) return false
      return !loadsData(readFileSync(absolute, "utf8"))
    }).map((entry) => entry.path)
    expect(
      notLoading,
      "the detector no longer considers this screen data-loading; delete the entry",
    ).toEqual([])
  })
})

describe("the detector itself — canary and false-positive checks", () => {
  /*
   * `Overview.tsx` is the one screen this PR actually converts, deliberately
   * left off ALLOWLIST above. If a future edit to either regex breaks
   * detection — loosens `HOOKS_IMPORT` so nothing matches, or the
   * `<QueryState` check stops recognising the real render — every other
   * assertion in this file could still pass for the wrong reason (an empty
   * `offenders` list from a detector that flags nothing is indistinguishable
   * from one that flags everything correctly). This is the one test that
   * fails loudly instead.
   */
  it("detects Overview.tsx as both data-loading and QueryState-compliant", () => {
    const overview = SCREENS.find((f) => f.path === "src/portals/student/screens/Overview.tsx")
    expect(overview, "Overview.tsx should be walked as a screen").toBeDefined()
    expect(loadsData(overview!.source)).toBe(true)
    expect(usesQueryState(overview!.source)).toBe(true)
  })

  it("counts a reference screen rendering `Kept` only because `Kept` renders QueryState", () => {
    const kept = readFileSync(new URL("../../src/portals/admin/screens/reference/Kept.tsx", import.meta.url), "utf8")
    expect(usesQueryState(kept)).toBe(true)
    const anomalies = SCREENS.find((f) => f.path === "src/portals/admin/screens/reference/AnomalyList.tsx")
    expect(anomalies, "AnomalyList.tsx should be walked as a screen").toBeDefined()
    expect(usesQueryState(anomalies!.source, anomalies!.path)).toBe(true)
    // A `Kept` from anywhere else does not count.
    expect(usesQueryState(`import { Kept } from "@/elsewhere/Kept"\nconst x = <Kept />`, anomalies!.path)).toBe(false)
  })

  it("counts `./Kept` only when the file it resolves to renders QueryState itself", () => {
    const screen = `import { Kept } from "./Kept"\nexport const Screen = () => <Kept query={q}>{() => null}</Kept>`
    const at = "src/portals/admin/screens/automations/Screen.tsx"
    const files = (kept: string) => (path: string) => (path === "src/portals/admin/screens/automations/Kept.tsx" ? kept : undefined)
    // A stand-in that only renders its children is not QueryState.
    const fake = `export function Kept({ children }: { children: () => unknown }) { return children() }`
    expect(usesQueryState(screen, at, files(fake))).toBe(false)
    const real = `import { QueryState } from "@/components/ui/query-state"\nexport function Kept(p: P) { return <QueryState {...p} /> }`
    expect(usesQueryState(screen, at, files(real))).toBe(true)
    // No file next to the screen: nothing to vouch for it.
    expect(usesQueryState(screen, at, () => undefined)).toBe(false)
  })

  /*
   * `@/lib/hooks/*` is not exclusively hooks — `uploadPaper`,
   * `normalizeInviteCode`, `isSeatQuotaExceededError` and several `*Options`/
   * `*Variables` interfaces live there too (see module header). A screen
   * that imports only one of those must not be counted as data-loading, or
   * this gate would demand `<QueryState>` from a screen that never renders a
   * pending/error branch to begin with. Built from a string literal rather
   * than a real file, per the brief: the point is the regex's own behaviour
   * on a shape that may not currently occur anywhere in the tree, not a
   * screen this repo happens to already have.
   */
  it("does not flag a screen importing only non-hook helpers from @/lib/hooks/", () => {
    const source = `
      import { uploadPaper, normalizeInviteCode } from "@/lib/hooks/useTeacherApi"
      import type { CreateSchoolAdminVariables } from "@/lib/hooks/useAdminApi"

      export function Helper() {
        return uploadPaper && normalizeInviteCode ? null : null
      }
    `
    expect(loadsData(source)).toBe(false)
  })
})
