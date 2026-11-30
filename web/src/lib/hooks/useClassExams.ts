// L8 — class exam query hooks. Keys sit under ["teacher","class",classId] so
// useUnshareClassPaper / useReshareClassPaper already invalidate them.
import { useQuery, type UseQueryResult } from "@tanstack/react-query"
import {
  classExamKeys,
  fetchClassExam,
  fetchClassExams,
  fetchExamQuestionAnswers,
  fetchStudentPaper,
} from "@/lib/classExamApi"
import type { ClassExam, ClassExamList, ExamQuestionAnswers, StudentPaper } from "@/lib/classExamTypes"

export function useClassExams(classId: string | undefined): UseQueryResult<ClassExamList, Error> {
  return useQuery({
    queryKey: classExamKeys.list(classId ?? ""),
    queryFn: () => fetchClassExams(classId as string),
    enabled: !!classId,
  })
}

export function useClassExam(
  classId: string | undefined,
  examKey: string | undefined,
): UseQueryResult<ClassExam, Error> {
  return useQuery({
    queryKey: classExamKeys.exam(classId ?? "", examKey ?? ""),
    queryFn: () => fetchClassExam(classId as string, examKey as string),
    enabled: !!classId && !!examKey,
  })
}

export function useExamQuestionAnswers(
  classId: string | undefined,
  examKey: string | undefined,
  questionId: string | null,
): UseQueryResult<ExamQuestionAnswers, Error> {
  return useQuery({
    queryKey: classExamKeys.question(classId ?? "", examKey ?? "", questionId ?? ""),
    queryFn: () => fetchExamQuestionAnswers(classId as string, examKey as string, questionId as string),
    enabled: !!classId && !!examKey && !!questionId,
  })
}

export function useStudentPaper(
  studentId: string | undefined,
  attemptId: string | undefined,
): UseQueryResult<StudentPaper, Error> {
  return useQuery({
    queryKey: classExamKeys.studentPaper(studentId ?? "", attemptId ?? ""),
    queryFn: () => fetchStudentPaper(studentId as string, attemptId as string),
    enabled: !!studentId && !!attemptId,
  })
}
