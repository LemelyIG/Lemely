// L8 — class exam analytics (`lemely/web/routers/class_exams.py`).
import { fetchBlobUrl, request } from "@/lib/api"
import type { ClassExam, ClassExamList, ExamQuestionAnswers, StudentPaper } from "@/lib/classExamTypes"

const enc = encodeURIComponent

export const classExamPaths = {
  list: (classId: string) => `/classes/${enc(classId)}/analytics/exams`,
  exam: (classId: string, examKey: string) => `/classes/${enc(classId)}/analytics/exams/${enc(examKey)}`,
  question: (classId: string, examKey: string, questionId: string) =>
    `/classes/${enc(classId)}/analytics/exams/${enc(examKey)}/questions/${enc(questionId)}`,
  marksCsv: (classId: string, examKey: string) =>
    `/classes/${enc(classId)}/analytics/exams/${enc(examKey)}/marks.csv`,
  studentPaper: (studentId: string, attemptId: string) =>
    `/teacher/students/${enc(studentId)}/papers/${enc(attemptId)}`,
}

export const classExamKeys = {
  list: (classId: string) => ["teacher", "class", classId, "exams"] as const,
  exam: (classId: string, examKey: string) => ["teacher", "class", classId, "exam", examKey] as const,
  question: (classId: string, examKey: string, questionId: string) =>
    ["teacher", "class", classId, "exam", examKey, "question", questionId] as const,
  studentPaper: (studentId: string, attemptId: string) =>
    ["teacher", "student", studentId, "paper", attemptId] as const,
}

export const fetchClassExams = (classId: string) => request<ClassExamList>(classExamPaths.list(classId))
export const fetchClassExam = (classId: string, examKey: string) =>
  request<ClassExam>(classExamPaths.exam(classId, examKey))
export const fetchExamQuestionAnswers = (classId: string, examKey: string, questionId: string) =>
  request<ExamQuestionAnswers>(classExamPaths.question(classId, examKey, questionId))
export const fetchStudentPaper = (studentId: string, attemptId: string) =>
  request<StudentPaper>(classExamPaths.studentPaper(studentId, attemptId))

/** The saved file name: letters, combining marks (Arabic harakat) and digits of any script are kept (an Arabic class name stays readable), other punctuation becomes a dash. */
export function marksFileName(className: string, code: string, session: string): string {
  const raw = `${className} ${code} ${session}`
  return `${raw.replace(/[^\p{L}\p{M}\p{N} _-]/gu, "-").trim()}.csv`
}

/** Fetch the CSV with the session's auth, then save it through a temporary link. */
export async function downloadExamMarks(classId: string, examKey: string, fileName: string): Promise<void> {
  const url = await fetchBlobUrl(classExamPaths.marksCsv(classId, examKey))
  try {
    const a = document.createElement("a")
    a.href = url
    a.download = fileName
    document.body.appendChild(a)
    a.click()
    a.remove()
  } finally {
    // Some browsers read the blob after click() returns, so release it on a later turn.
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }
}
