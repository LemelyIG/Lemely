/* Every word the cover-name linking flow shows lives here, so the copy is read, changed and checked in one place. */

const papers = (n: number): string => `${n} ${n === 1 ? "paper" : "papers"}`

export const LINK_COPY = {
  reading: "Finding the student’s name…",
  markedAs: (name: string): string => `Marked as ${name}`,
  change: "change",
  weak: "Who is this paper for?",
  weakHint: "Our best guess is first.",
  noName: "We couldn’t read a name on this paper.",
  noMatch: "This name isn’t in your classes.",
  noRoster: "Add students to a class to link papers to them. Marking carries on.",
  readFailed: "We couldn’t check the name just now.",
  declined: "Not linked to a student",
  saveFailed: "We couldn’t save that. Try again.",
  taken: (name: string): string => `Another paper in this upload is already ${name}’s.`,
  leftClass: "This student has left your class.",
  moved: (to: string, from: string): string => `Moved to ${to}. ${from} can no longer see it.`,
  notShown: "Not shown to the student yet",
  chooseStudent: "Choose student",
  leaveUnlinked: "Leave it unlinked",
  goToClasses: "Go to classes",
  tryAgain: "Try again",
} as const

export const BATCH_COPY = {
  unreleased: (n: number, marked: number): string => `${papers(n)} · ${marked} marked · not released to students yet`,
  released: (n: number): string => `${papers(n)} · released to students`,
  noneLinked: (n: number): string => `${papers(n)} · none linked to a student`,
  checkNames: "Check names",
  release: "Release",
  open: "Open",
  releaseToStudents: "Release to students",
  releasedNote: "Released to students",
  releaseFailed: "We couldn’t release these papers. Try again.",
  nothingToRelease: "Nothing is ready to release yet.",
  sheetTitle: "Check names",
  sheetHint: "Not released to students yet.",
  noPapers: "No papers in this upload yet.",
  stillSending: "Still sending files",
  releaseHeld: "Still sending files. You can release once they’re all in.",
  loadFailed: "We couldn’t load these papers.",
  nameNeedsYou: (n: number): string => `${n} ${n === 1 ? "name needs" : "names need"} you`,
  toReview: (n: number): string => `${n} to review`,
} as const

export const RELEASE_COPY = {
  title: (n: number): string => `Release ${papers(n)} to students?`,
  body: "Each student and their parents will see their marks.",
  missing: (k: number): string =>
    k === 1
      ? "1 paper still needs a name. It’ll be released when you choose one."
      : `${k} papers still need a name. They’ll be released when you choose one.`,
  confirm: "Release",
  pending: "Releasing…",
  cancel: "Not yet",
} as const

export const PAPER_STATE_COPY = {
  pending: "Waiting",
  processing: "Marking",
  complete: "Marked",
  failed: "Stopped",
} as const

export const PICKER_COPY = {
  title: "Who is this paper for?",
  bestGuess: "Best guess",
  notInList: "Not in this list",
  search: "Search students",
  clearSearch: "Clear search",
  noResult: (query: string): string => `No one called “${query}” in your classes.`,
  loadFailed: "We couldn’t load your students.",
  empty: "No students in your classes yet.",
} as const

export const CLASS_PICKER_COPY = {
  title: "Which class?",
  row: (className: string, n: number): string => `${className} · ${papers(n)}`,
} as const

export const DROP_ZONE_COPY = {
  line1: "Drop one PDF per student. You can add the whole class at once.",
  line2: "We’ll read each name from the cover page.",
  noClasses: "Papers are still marked. Add a class to link them to students.",
  goToClasses: "Go to classes",
} as const

/** The grading ledger (/teacher/grading): lifecycle chips, actions and the empty path. */
export const LEDGER_COPY = {
  title: "Grading",
  openQueue: "Open review queue",
  upload: "Upload papers",
  markingAnswer: (done: number, total: number): string => `Marking answer ${done} of ${total}`,
  chip: {
    processing: "Marking",
    failed: "Stopped",
    review: "Needs review",
    waiting: "Waiting to be released",
    marked: "Marked",
    released: "Released",
  },
  funnel: {
    processing: "Marking",
    review: "Need review",
    waiting: "Waiting to be released",
    released: "Released",
  },
  tab: { all: "All", processing: "Marking", review: "Needs review", waiting: "Waiting to be released", released: "Released" },
  action: {
    review: (n: number): string => (n > 1 ? `Review ${n}` : "Review"),
    release: "Release",
    retry: "Try again",
    open: "Open",
  },
  sheetAction: {
    review: (n: number): string => (n === 1 ? "Review 1 answer" : n > 1 ? `Review ${n} answers` : "Review answers"),
    release: "Release to students",
    open: "Open marked paper",
  },
  next: {
    review: (n: number, hasBatch: boolean): string =>
      `${n === 1 ? "1 answer needs" : `${n} answers need`} your look.${hasBatch ? " Finish the review, then this paper waits to be released." : ""}`,
    waiting: "Not shown to the student yet. Release it with its batch.",
    released: "Released. The student and their parents can see the marks.",
  },
  linkStudent: "Link a student",
  details: (title: string): string => `Details: ${title}`,
  score: { marks: "Marks", confidence: "Confidence", answers: "Answers" },
  answersConfirmed: (confirmed: number, total: number): string => `${confirmed} of ${total} confirmed`,
  sections: { detected: "Detected", steps: "Steps" },
  stepNote: {
    pages: (n: number): string => `${n} ${n === 1 ? "page" : "pages"} read`,
    aligned: "Matched to the mark scheme",
    marked: (n: number): string => `${n} ${n === 1 ? "answer" : "answers"} marked`,
    graded: (pct: number, review: number): string =>
      review > 0 ? `Confidence ${pct}% · ${review === 1 ? "1 answer needs" : `${review} answers need`} a look` : `Confidence ${pct}%`,
    failed: "Stopped here",
    waiting: "Waiting",
  },
  noDetected: { processing: "Reading this scan’s exam details…", none: "No exam details found on this paper." },
  loadingLabel: "Loading papers…",
  detailLoading: "Loading paper details…",
  detailError: "We couldn’t load this paper’s details.",
  batchLoadError: "We couldn’t load this batch. Close this and try again.",
  loadError: "We couldn’t load your papers. Nothing has been lost.",
  offline: "You’re offline. Your papers will load when you’re back online.",
  empty: {
    title: "No papers to grade yet",
    body: "Upload scanned papers and they’ll show up here while they’re marked. You decide when students see their marks.",
    path: [
      { title: "Marking", body: "We read and mark each paper as it arrives." },
      { title: "Needs review", body: "Answers we’re unsure about wait for your look." },
      { title: "Waiting to be released", body: "Marked and reviewed. Students don’t see it yet." },
      { title: "Released", body: "Students and parents see the marks." },
    ],
  },
  steps: ["Read", "Aligned", "Marked", "Graded"],
  track: {
    working: ["Reading the pages…", "Matching the mark scheme…", "Marking the answers…", "Working out the grade…"],
    stoppedAt: ["Stopped at reading", "Stopped at matching the mark scheme", "Stopped at marking", "Stopped at grading"],
    allMarked: "All answers marked",
    belowBar: (n: number): string => `${n === 1 ? "1 answer needs" : `${n} answers need`} a look`,
  },
  nameFrom: { auto: "Name read from the cover", confirmed: "Linked by you" },
  untitled: "Untitled paper",
  findingName: "Finding the student’s name…",
  sparse: "Have the rest of the class? Upload them and they’ll join this list.",
  nothingInTab: "Nothing here right now.",
} as const
