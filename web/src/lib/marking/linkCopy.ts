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
  unreleased: (n: number, marked: number): string => `${papers(n)} · ${marked} marked · only you can see these`,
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
  sheetHint: "Only you can see these until you release them.",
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
